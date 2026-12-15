"""API contract and fuzz testing with Schemathesis against the product running on the job's private network: every operation in the
product's OpenAPI document is exercised with generated inputs and checked for schema conformance, status-code conformance, content
types and server errors. One result per operation (capability `contract`), plus `fuzz` for the session. Needs the product service."""
from __future__ import annotations

import re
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
    StepStatus,
)

ST_IMAGE = "schemathesis/schemathesis:3.39.6"
OPENAPI_CANDIDATES = ["openapi.json", "openapi.yaml", "openapi.yml", "swagger.json", "docs/openapi.json", "api/openapi.yaml", "spec/openapi.yaml"]


class SchemathesisPlugin:
    meta = PluginMeta(id="schemathesis", version="0.1.0", api_version="0.1", capabilities=["contract", "fuzz", "api", "backward_compatibility"], domains=["A", "D"],
                      permissions=PermissionManifest(safety_class=SafetyClass.BENIGN), first_party=True, image=ST_IMAGE)

    def __init__(self) -> None:
        self.image: str | None = None

    def health_check(self) -> Health:
        return Health(docker_available(), "docker available" if docker_available() else "docker unavailable: planning only")

    def check_compatibility(self, ctx: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True)

    def estimate_resources(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {"cpus": 1.0, "memory_mb": 1024, "timeout_s": 900}

    def discover(self, repo: Path) -> Detection:
        specs = [c for c in OPENAPI_CANDIDATES if (repo / c).exists()] if repo.exists() else []
        return Detection(present=True, conventions={"spec_files": specs}, notes=[f"checked-in OpenAPI: {specs}" if specs else "no checked-in OpenAPI; the running service's /openapi.json is used"])

    def prepare(self, env: Environment, plan: dict[str, Any]) -> ValidationResult:
        if not docker_available():
            return ValidationResult(False, ["docker unavailable"])
        try:
            self.image = ensure_image("schemathesis", f"FROM {ST_IMAGE}\nENV HOME=/tmp HYPOTHESIS_STORAGE_DIRECTORY=/tmp/.hypothesis\nENTRYPOINT []\nCMD [\"sh\"]\n", {}, audit=plan.get("audit"))
        except Exception as e:  # noqa: BLE001
            return ValidationResult(False, [str(e)[:1500]])
        return ValidationResult(True, [f"image {self.image}"])

    def generate(self, plan: dict[str, Any], conventions: dict[str, Any], mode: str) -> Bundle:
        eps = [e for e in plan.get("endpoints", []) if e["method"] in ("GET", "POST", "PUT", "PATCH", "DELETE")]
        tests = {f"contract:schemathesis::{e['method']} {e['path']}": {"case_id": None, "capability_id": "contract", "node_ids": [e["id"]], "policy": True} for e in eps}
        tests["contract:schemathesis::session"] = {"case_id": None, "capability_id": "fuzz", "node_ids": [e["id"] for e in eps][:20], "policy": True}
        changed = {e["id"] for e in eps} & set(plan.get("changed_symbols", []))
        files = {"qa_generated/schemathesis.txt": "operations under contract/fuzz test:\n" + "\n".join(f"{e['method']} {e['path']}" for e in eps) + "\n"}
        return Bundle(files=files, mode=mode, tests=tests, notes=[f"{len(eps)} operations; checks: not_a_server_error, status_code_conformance, content_type_conformance, "
                                                                 f"response_schema_conformance, response_headers_conformance" + (f"; {len(changed)} changed" if changed else "")])

    def validate(self, bundle: Bundle) -> ValidationResult:
        return ValidationResult(True)

    def dry_run(self, bundle: Bundle, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["requests go only to the product service on the job network; nothing leaves the sandbox"])

    def build_job(self, bundle: Bundle, env: Environment, workspace_id: str, product_id: str, *, repo_root: Path | None = None, plan: dict[str, Any] | None = None,
                  **_: Any) -> ExecutionJob:
        if not self.image:
            raise RuntimeError("call prepare() first")
        plan = plan or {}
        service = plan.get("service") or {}
        spec = ServiceSpec.model_validate(service["spec"]) if service.get("spec") else None
        if spec is None:
            raise RuntimeError("schemathesis needs the product running as a sandbox service (`qa product service <id> --detect`)")
        sc = from_config(service.get("config") or {})
        deps = plan.get("dependencies") or []
        spec = spec.model_copy(update={"env": {**spec.env, **dependency_env(deps)}})   # database, model and other dependencies start with it
        base = f"http://{spec.name}:{spec.port}"
        schema = f"{base}{sc.openapi_path or '/openapi.json'}"
        max_examples = int((plan.get("security_config") or {}).get("fuzz_examples", 25))
        skip = "logout|revoke|refresh|rotate|reset|password|destroy|purge"
        fuzz = (f"schemathesis run {schema} --experimental=openapi-3.1 --exclude-path-regex \"($skip)\" "
                f"--checks all --hypothesis-max-examples {max_examples} --hypothesis-deadline 5000 --request-timeout 10000 "
                "--junit-xml /work/schemathesis-junit.xml --show-trace --max-failures 50 "
                '${QA_AUTH_HEADER_VALUE:+-H "${QA_AUTH_HEADER_NAME:-Authorization}: $QA_AUTH_HEADER_VALUE"} '
                "> /work/schemathesis.log 2>&1")
        # killed part-way (an operation whose input makes the response grow without bound exhausts memory): keep that run's log, which
        # names the operation, and fuzz once more without it so every other operation still gets a full report
        script = " && ".join([
            login_shell("python3"),
            (f"skip='{skip}'; {fuzz}; code=$?; "
             "killed=$(grep -E '^(GET|POST|PUT|PATCH|DELETE) [^ ]+ Killed' /work/schemathesis.log | tail -1 | cut -d' ' -f2); "
             'if [ -n "$killed" ]; then cp /work/schemathesis.log /work/schemathesis-killed.log; '
             f'skip="$skip|^$killed\\$"; {fuzz}; code=$?; fi; '
             "echo $code > /work/exit.txt; exit 0"),
        ])
        return ExecutionJob(workspace_id=workspace_id, product_id=product_id, plugin_id=self.meta.id, capability_ids=["contract", "fuzz"], safety_class=SafetyClass.BENIGN,
                            environment_id=env.id, image=self.image, inputs={f"generated/{p}": c for p, c in bundle.files.items()}, command=["sh", "-c", script],
                            services=[*dependency_services(deps), spec], quota=ResourceQuota(cpus=1.0, memory_mb=2048, timeout_s=900),
                            env={"QA_BASE_URL": base, "QA_ENV": env.id, **auth_env(sc)})

    def normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]:
        junit = next((e for e in evidence if e.labels.get("file") == "schemathesis-junit.xml"), None)
        log = next((read(e).decode(errors="replace") for e in evidence if e.labels.get("file") == "schemathesis.log"), "")
        if junit is None:
            return [ExecutionResult(job_id=job.id, test_id="contract:schemathesis::session", status=StepStatus.ERROR, message=(log[-1500:] or f"job {job.status}: {job.status_reason}"),
                                    evidence_ids=[e.id for e in evidence])]
        text = read(junit).decode(errors="replace")
        out: list[ExecutionResult] = []
        n_fail = 0
        for m in re.finditer(r'<testcase [^>]*?name="([^"]*)"[^>]*?(?:/>|>(.*?)</testcase>)', text, re.DOTALL):
            name, body = _unescape(m.group(1)), m.group(2) or ""
            failed = "<failure" in body or "<error" in body
            n_fail += failed
            msgs = [_unescape(x) for x in re.findall(r'<(?:failure|error)[^>]*?message="([^"]*)"', body, re.DOTALL)]
            detail = re.sub(r"[ \t]+", " ", " | ".join(m.split("Reproduce with:")[0].strip() for m in msgs))[:900] or re.sub(r"\s+", " ", _unescape(re.sub(r"<[^>]+>", " ", body)))[:700]
            out.append(ExecutionResult(job_id=job.id, test_id=f"contract:schemathesis::{name}", status=StepStatus.FAIL if failed else StepStatus.PASS,
                                       message=detail if failed else "all checks passed", evidence_ids=[junit.id]))
        if not out:
            out = _from_progress(job, log, [e.id for e in evidence])
            n_fail = sum(r.status != StepStatus.PASS for r in out)
        killed_log = next((read(e).decode(errors="replace") for e in evidence if e.labels.get("file") == "schemathesis-killed.log"), "")
        seen = {r.test_id for r in out}
        for r in _from_progress(job, killed_log, [e.id for e in evidence]):
            if "killed while testing" in r.message and r.test_id not in seen:
                out.append(r)
                n_fail += 1
        total = len(out)
        out.append(ExecutionResult(job_id=job.id, test_id="contract:schemathesis::session", status=StepStatus.PASS if total and not n_fail else (StepStatus.FAIL if n_fail else StepStatus.ERROR),
                                   message=f"{total} operations fuzzed, {n_fail} with failures" if total else f"no operations tested: {log[-600:]}", evidence_ids=[junit.id]))
        return out

    def cleanup(self, job: ExecutionJob) -> ValidationResult:
        return ValidationResult(True)

    def verify_recovery(self, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["benign"])


def _unescape(s: str) -> str:
    return s.replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").replace("&#10;", "\n")


PROGRESS = re.compile(r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) (\S+) ([.FEXS]+|Killed)\s*(?:\[\s*\d+%\])?\s*$", re.MULTILINE)


def _from_progress(job: ExecutionJob, log: str, evidence_ids: list[str]) -> list[ExecutionResult]:
    """When the run ends before its report is written (killed), the progress lines still say which operations passed, which failed,
    and which one was running when it was killed: an input there may make the service or its response grow without bound."""
    out = []
    for m in PROGRESS.finditer(log):
        op, marks = f"{m.group(1)} {m.group(2)}", m.group(3)
        if marks == "Killed":
            out.append(ExecutionResult(job_id=job.id, test_id=f"contract:schemathesis::{op}", status=StepStatus.FAIL, evidence_ids=evidence_ids,
                                       message=("the fuzzing run was killed while testing this operation (memory or another hard limit): an input may make "
                                                "the service or its response grow without bound; check limits on its parameters")))
        elif set(marks) <= {"."}:
            out.append(ExecutionResult(job_id=job.id, test_id=f"contract:schemathesis::{op}", status=StepStatus.PASS, message="all checks passed", evidence_ids=evidence_ids))
        elif "S" not in marks:
            out.append(ExecutionResult(job_id=job.id, test_id=f"contract:schemathesis::{op}", status=StepStatus.FAIL, evidence_ids=evidence_ids,
                                       message="failed a check (details were lost: the run was killed before its report was written; rerun this operation)"))
    return out
