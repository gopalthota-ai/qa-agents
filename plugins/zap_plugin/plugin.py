"""Dynamic application security testing with OWASP ZAP's API scan against the product running on the job's private network: the
product's OpenAPI document drives a passive and active scan of the job's own ephemeral instance (never a shared environment, so the job
stays benign for the environment). Alerts are judged by policies/security.yaml (`dast.fail_on`); one result `security:zap::dast`."""
from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

from plugins._sdk import (
    Bundle,
    Detection,
    Health,
    PermissionManifest,
    PluginMeta,
    ValidationResult,
    docker_available,
    ensure_image,
)
from plugins._sdk.security import Finding, load_security_policy, scan_result
from plugins._sdk.stubs import dependency_env, dependency_services
from plugins._sdk.sut import auth_env, from_config, login_shell
from qa_core.schemas import (
    Environment,
    Evidence,
    ExecutionJob,
    ExecutionResult,
    ResourceQuota,
    SafetyClass,
    ServiceSpec,
)

ZAP_IMAGE = "ghcr.io/zaproxy/zaproxy:stable"
RISK = {"3": "High", "2": "Medium", "1": "Low", "0": "Informational"}


def parse_zap(raw: bytes, policy: dict[str, Any] | None = None) -> tuple[list[Finding], list[Finding]]:
    pol = policy if policy is not None else (load_security_policy().get("dast") or {})
    fail_on = set(pol.get("fail_on") or ["High"])
    ignore = {str(x) for x in pol.get("ignore_alerts") or []}
    doc = json.loads(raw or b"{}")
    findings: list[Finding] = []
    for site in doc.get("site") or []:
        for a in site.get("alerts") or []:
            if str(a.get("pluginid")) in ignore:
                continue
            inst = (a.get("instances") or [{}])[0]
            findings.append(Finding(rule=f"zap-{a.get('pluginid')}", severity=RISK.get(str(a.get("riskcode")), "Informational"),
                                    path=f"{inst.get('method', '')} {inst.get('uri', '')}".strip(), line=0,
                                    message=f"{a.get('alert') or a.get('name')} ({a.get('count', len(a.get('instances') or []))} instance(s))"))
    order = ["High", "Medium", "Low", "Informational"]
    findings.sort(key=lambda f: order.index(f.severity) if f.severity in order else 9)
    return findings, [f for f in findings if f.severity in fail_on]


class ZapPlugin:
    meta = PluginMeta(id="zap", version="0.1.0", api_version="0.1", capabilities=["dast", "api_security"], domains=["D"],
                      permissions=PermissionManifest(safety_class=SafetyClass.BENIGN), first_party=True, image=ZAP_IMAGE)

    def __init__(self) -> None:
        self.image: str | None = None

    def health_check(self) -> Health:
        return Health(docker_available(), "docker available" if docker_available() else "docker unavailable: planning only")

    def check_compatibility(self, ctx: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True)

    def estimate_resources(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {"cpus": 2.0, "memory_mb": 3072, "timeout_s": 1200}

    def discover(self, repo: Path) -> Detection:
        return Detection(present=True, notes=["scans the running service through its OpenAPI document"])

    def generate(self, plan: dict[str, Any], conventions: dict[str, Any], mode: str) -> Bundle:
        eps = [e for e in plan.get("endpoints", []) if e["method"] in ("GET", "POST", "PUT", "PATCH", "DELETE")]
        if not eps:
            return Bundle(mode=mode, notes=["no HTTP endpoints in the graph: nothing to scan"])
        return Bundle(mode=mode, tests={"security:zap::dast": {"case_id": None, "capability_id": "dast", "node_ids": [e["id"] for e in eps][:30], "policy": True}},
                      files={"qa_generated/zap-scope.json": json.dumps({"endpoints": [f"{e['method']} {e['path']}" for e in eps]}, indent=1)},
                      notes=[f"{len(eps)} operations in scope"])

    def validate(self, bundle: Bundle) -> ValidationResult:
        return ValidationResult(True)

    def dry_run(self, bundle: Bundle, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["active scan targets only the job's own instance of the product on the job network"])

    def prepare(self, env: Environment, plan: dict[str, Any]) -> ValidationResult:
        if not docker_available():
            return ValidationResult(False, ["docker unavailable"])
        try:
            self.image = ensure_image("zap", f"FROM {ZAP_IMAGE}\nUSER root\nRUN rm -rf /zap/wrk && ln -s /work /zap/wrk\nUSER zap\nENV HOME=/tmp JAVA_TOOL_OPTIONS=-Duser.home=/tmp\n"
                                             "ENTRYPOINT []\nCMD [\"sh\"]\n", {}, audit=plan.get("audit"))
        except Exception as e:  # noqa: BLE001
            return ValidationResult(False, [str(e)[:1500]])
        return ValidationResult(True, [f"image {self.image}"])

    def build_job(self, bundle: Bundle, env: Environment, workspace_id: str, product_id: str, *, repo_root: Path | None = None, plan: dict[str, Any] | None = None,
                  **_: Any) -> ExecutionJob:
        if not self.image:
            raise RuntimeError("call prepare() first")
        plan = plan or {}
        service = plan.get("service") or {}
        spec = ServiceSpec.model_validate(service["spec"]) if service.get("spec") else None
        if spec is None:
            raise RuntimeError("zap needs the product running as a sandbox service (`qa product service <id> --detect`)")
        deps = plan.get("dependencies") or []
        spec = spec.model_copy(update={"env": {**spec.env, **dependency_env(deps)}})
        sc = from_config(service.get("config") or {})
        base = f"http://{spec.name}:{spec.port}"
        minutes = int((load_security_policy().get("dast") or {}).get("max_scan_minutes", 5))
        cfg = f"-config scanner.maxScanDurationInMins={minutes} -config scanner.maxRuleDurationInMins=1 -config scanner.threadPerHost=4"
        auth = ("-config replacer.full_list\\(0\\).description=auth -config replacer.full_list\\(0\\).enabled=true "
                "-config replacer.full_list\\(0\\).matchtype=REQ_HEADER -config replacer.full_list\\(0\\).matchstr=${QA_AUTH_HEADER_NAME:-Authorization} "
                "-config replacer.full_list\\(0\\).regex=false -config replacer.full_list\\(0\\).replacement=\\\"$QA_AUTH_HEADER_VALUE\\\"")
        scan = (f"zap-api-scan.py -t {shlex.quote(base + (sc.openapi_path or '/openapi.json'))} -f openapi -J zap.json -I -d "
                f"-z \"{cfg} ${{QA_AUTH_HEADER_VALUE:+{auth}}}\" > /work/zap.log 2>&1; echo $? > /work/exit.txt")
        # ZAP runs as the sandbox user with its home on tmpfs; the scan policies ship in the image user's home
        script = " && ".join(["mkdir -p /tmp/.ZAP/policies", "cp /home/zap/.ZAP/policies/*.policy /tmp/.ZAP/policies/", "cd /work",
                              login_shell("python3"), f"({scan})"]) + "; exit 0"
        return ExecutionJob(workspace_id=workspace_id, product_id=product_id, plugin_id=self.meta.id, capability_ids=["dast", "api_security"], safety_class=SafetyClass.BENIGN,
                            environment_id=env.id, image=self.image, inputs={f"generated/{p}": c for p, c in bundle.files.items()}, command=["sh", "-c", script],
                            services=[*dependency_services(deps), spec], quota=ResourceQuota(cpus=2.0, memory_mb=3072, timeout_s=60 * (minutes + 12)),
                            env={"QA_BASE_URL": base, "QA_ENV": env.id, **auth_env(sc)})

    def normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]:
        report = next((e for e in evidence if e.labels.get("file") == "zap.json"), None)
        log = next((read(e).decode(errors="replace") for e in evidence if e.labels.get("file") == "zap.log"), "")
        if report is None:
            return [scan_result(job, "dast", "zap", [], [], [e.id for e in evidence], "", error=f"no ZAP report: {log[-1200:] or job.status_reason}")]
        try:
            findings, failing = parse_zap(read(report))
        except (json.JSONDecodeError, AttributeError) as e:
            return [scan_result(job, "dast", "zap", [], [], [report.id], "", error=f"unreadable ZAP report: {e}")]
        return [scan_result(job, "dast", "zap", findings, failing, [report.id], "API scan of the job's own product instance")]

    def cleanup(self, job: ExecutionJob) -> ValidationResult:
        return ValidationResult(True)

    def verify_recovery(self, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["benign"])
