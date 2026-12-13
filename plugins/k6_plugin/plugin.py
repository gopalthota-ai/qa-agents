"""k6 plugin: cohort-weighted workload models executed against the product running on the job's private network, with SLO
thresholds from the product profile. Without a declared SLO the load result is BLOCKED (never PASS). Smoke: 1 VU sanity run."""
from __future__ import annotations

import json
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
from plugins._sdk.sut import auth_env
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

K6_IMAGE = "grafana/k6:0.55.0"
SCALE_RATE = {"small": 2, "medium": 5, "large": 10, "xl": 20}      # requests/s per cohort in the sandbox (assumed unless cohorts declare rates)
SANDBOX_DURATION = "20s"
# endpoints that change the caller's own session or destroy state do not belong in a steady workload shared by all VUs
STATE_CHANGING_RE = re.compile(r"(logout|revoke|refresh|rotate|reset|password|delete|destroy|purge|wipe)", re.IGNORECASE)
SMOKE_RE = re.compile(r"^/(health|healthz|ready|readyz|live|status|ping|version)?/?$")


def workload_endpoints(plan: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in plan.get("endpoints", []) if e["method"] in ("GET", "POST") and not e.get("path_params") and not STATE_CHANGING_RE.search(e["path"])]


def _tag(ep: dict[str, Any]) -> str:
    return re.sub(r"[^A-Za-z0-9_]+", "_", f"{ep['method']}_{ep['path']}").strip("_")


def sample_json(model: dict[str, Any] | None) -> dict[str, Any]:
    if not model:
        return {}
    out: dict[str, Any] = {}
    for f in model.get("fields", []):
        if not model.get("field_required", {}).get(f, True):
            continue
        t = str(model.get("field_types", {}).get(f, "str"))
        low = f.lower()
        if "email" in low:
            out[f] = "user@example.test"
        elif re.search(r"password|secret", low):
            out[f] = "pw-x"
        elif re.search(r"amount|cents|price|total|quantity|count", low):
            out[f] = 1000
        elif low.endswith("_id") or low == "id":
            out[f] = "c1"
        elif t.startswith("int"):
            out[f] = 1
        elif t.startswith("float"):
            out[f] = 1.0
        elif t.startswith("bool"):
            out[f] = True
        else:
            out[f] = "x"
    return out


def slo_for(slos: dict[str, Any], ep: dict[str, Any]) -> dict[str, float] | None:
    key = f"{ep['method']} {ep['path']}"
    spec = slos.get(key) or slos.get("default")
    return {k: float(v) for k, v in spec.items()} if isinstance(spec, dict) else None


class K6Plugin:
    meta = PluginMeta(id="k6", version="0.2.0", api_version="0.1", capabilities=["load", "perf_regression", "stress", "spike", "soak", "smoke"],
                      domains=["B"], permissions=PermissionManifest(safety_class=SafetyClass.BENIGN), first_party=True, image=K6_IMAGE)

    def __init__(self) -> None:
        self.image: str | None = None

    def health_check(self) -> Health:
        return Health(docker_available(), "docker available" if docker_available() else "docker unavailable: planning only")

    def check_compatibility(self, ctx: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True)

    def estimate_resources(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {"cpus": 1.0, "memory_mb": 512, "timeout_s": 600}

    def discover(self, repo: Path) -> Detection:
        scripts = [str(p.relative_to(repo)) for p in repo.rglob("*.js") if "node_modules" not in p.parts and "k6" in p.read_text(errors="ignore")[:2000]]
        return Detection(present=bool(scripts), conventions={"scripts": scripts[:20]}, notes=[f"{len(scripts)} existing k6 scripts"])

    def prepare(self, env: Environment, plan: dict[str, Any]) -> ValidationResult:
        if not docker_available():
            return ValidationResult(False, ["docker unavailable"])
        try:
            self.image = ensure_image("k6", f"FROM {K6_IMAGE}\n", {}, audit=plan.get("audit"))
        except Exception as e:  # noqa: BLE001
            return ValidationResult(False, [str(e)[:1500]])
        return ValidationResult(True, [f"image {self.image}"])

    # -- workload model ---------------------------------------------------------------------------------
    def workload_model(self, plan: dict[str, Any]) -> dict[str, Any]:
        """Per-cohort arrival rates for impacted endpoints. Numbers come from cohort data when present and are marked assumed otherwise."""
        cohorts = plan.get("cohorts") or [{"id": "all-customers", "user_scale": "medium", "share_of_customers": 1.0}]
        endpoints = workload_endpoints(plan)
        slos = plan.get("slos") or {}
        scenarios = []
        for c in cohorts:
            declared = c.get("requests_per_s")
            rate = float(declared) if declared else SCALE_RATE.get(str(c.get("user_scale", "medium")), 5)
            scenarios.append({"cohort": c["id"], "rate_per_s": rate, "assumed": declared is None, "duration": SANDBOX_DURATION, "flags": c.get("flags") or {},
                              "endpoints": [{"method": e["method"], "path": e["path"], "weight": 1, "slo": slo_for(slos, e)} for e in endpoints]})
        return {"scenarios": scenarios, "slos_declared": bool(slos), "note": "sandbox-scale rates; production rates belong in the cohort definitions (requests_per_s)"}

    # -- generation --------------------------------------------------------------------------------------
    def generate(self, plan: dict[str, Any], conventions: dict[str, Any], mode: str) -> Bundle:
        model = self.workload_model(plan)
        slos = plan.get("slos") or {}
        endpoints = workload_endpoints(plan)
        tests: dict[str, dict[str, Any]] = {}
        thresholds: dict[str, list[str]] = {"http_req_failed": ["rate<0.05"], "checks": ["rate>0.95"]}
        calls = []
        for e in endpoints:
            tag = _tag(e)
            slo = slo_for(slos, e)
            if slo and slo.get("p95_ms"):
                thresholds[f"http_req_duration{{endpoint:{tag}}}"] = [f"p(95)<{int(slo['p95_ms'])}"]
            if slo and slo.get("error_rate") is not None:
                thresholds[f"http_req_failed{{endpoint:{tag}}}"] = [f"rate<{slo['error_rate']}"]
            body = json.dumps(sample_json(e.get("body_model"))) if e["method"] == "POST" else None
            call = (f'http.post(`${{base}}{e["path"]}`, {json.dumps(body)}, {{ headers: {{ ...headers, "Content-Type": "application/json" }}, tags: {{ endpoint: "{tag}" }} }})'
                    if body is not None else f'http.get(`${{base}}{e["path"]}`, {{ headers, tags: {{ endpoint: "{tag}" }} }})')
            calls.append(f'  {{ const r = {call}; check(r, {{ "{e["method"]} {e["path"]} 2xx/3xx": (res) => res.status >= 200 && res.status < 400 }}); }}')
            cap = "smoke" if SMOKE_RE.match(e["path"]) and e["method"] == "GET" else "load"
            tests[f"test:qa_generated/k6-workload.js::{tag}"] = {"case_id": None, "capability_id": cap, "node_ids": [e["id"]], "policy": True, "slo": slo}
        scenarios = {}
        for s in model["scenarios"]:
            scenarios[re.sub(r"[^A-Za-z0-9_]", "_", s["cohort"])] = {"executor": "constant-arrival-rate", "rate": max(1, int(s["rate_per_s"])), "timeUnit": "1s",
                                                                    "duration": s["duration"], "preAllocatedVUs": 5, "maxVUs": 50, "exec": "workload",
                                                                    "tags": {"cohort": s["cohort"]}}
        workload = f'''// Generated by qa-agents (k6 plugin). qa-trace: capability=load nodes={",".join(e["id"] for e in endpoints)}
import http from "k6/http";
import {{ check, sleep }} from "k6";

export const options = {{ scenarios: {json.dumps(scenarios, indent=2)}, thresholds: {json.dumps(thresholds, indent=2)} }};
const base = __ENV.QA_BASE_URL;

export function setup() {{
  const path = __ENV.QA_AUTH_LOGIN_PATH;
  if (!path) return {{ headers: {{}} }};
  const r = http.post(`${{base}}${{path}}`, __ENV.QA_AUTH_BODY || "{{}}", {{ headers: {{ "Content-Type": "application/json" }} }});
  const token = r.json(__ENV.QA_AUTH_TOKEN_FIELD || "token");
  const name = __ENV.QA_AUTH_HEADER_NAME || "Authorization";
  const value = (__ENV.QA_AUTH_HEADER_FORMAT || "Bearer {{token}}").replace("{{token}}", token);
  return {{ headers: {{ [name]: value }} }};
}}

export function workload(data) {{
  const headers = data.headers;
{chr(10).join(calls) or '  { const r = http.get(`${base}/`, { headers }); check(r, { "root < 500": (res) => res.status < 500 }); }'}
  sleep(0.05);
}}

export default function (data) {{ workload(data); }}
'''
        files = {"qa_generated/k6-workload.js": workload, "qa_generated/workload-model.json": json.dumps(model, indent=2)}
        notes = [f"{len(model['scenarios'])} cohort scenarios; SLOs declared: {model['slos_declared']}"]
        if not model["slos_declared"]:
            notes.append("no SLO declared in the product profile: load results will be BLOCKED (`qa product service <id> --slo default=p95_ms:500,error_rate:0.01`)")
        return Bundle(files=files, mode=mode, tests=tests, notes=notes)

    def validate(self, bundle: Bundle) -> ValidationResult:
        src = bundle.files.get("qa_generated/k6-workload.js", "")
        ok = "export default function" in src and "check(" in src and src.count("{") == src.count("}")
        return ValidationResult(ok, [] if ok else ["k6 script malformed"])

    def dry_run(self, bundle: Bundle, env: Environment) -> ValidationResult:
        return ValidationResult(True, [f"{len(bundle.tests)} endpoint workloads; executes against the product service on the job network"])

    # -- execution ----------------------------------------------------------------------------------------
    def build_job(self, bundle: Bundle, env: Environment, workspace_id: str, product_id: str, *, repo_root: Path | None = None, plan: dict[str, Any] | None = None,
                  **_: Any) -> ExecutionJob:
        if not self.image:
            raise RuntimeError("call prepare() first")
        plan = plan or {}
        service = plan.get("service") or {}
        spec = ServiceSpec.model_validate(service["spec"]) if service.get("spec") else None
        if spec is None:
            raise RuntimeError("k6 needs the product running as a sandbox service (`qa product service <id> --detect`)")
        deps = dependency_services(plan.get("dependencies") or [])
        spec = spec.model_copy(update={"env": {**spec.env, **dependency_env(plan.get("dependencies") or [])}})
        base = f"http://{spec.name}:{spec.port}"
        caps = sorted({m["capability_id"] for m in bundle.tests.values()} | {"perf_regression"})
        return ExecutionJob(workspace_id=workspace_id, product_id=product_id, plugin_id=self.meta.id, capability_ids=caps, safety_class=SafetyClass.BENIGN,
                            environment_id=env.id, image=self.image, inputs={f"generated/{p}": c for p, c in bundle.files.items()},
                            command=["run", "--summary-export=/work/k6-summary.json", "--quiet", "/work/generated/qa_generated/k6-workload.js"],
                            services=[*deps, spec], quota=ResourceQuota(cpus=1.0, memory_mb=512, timeout_s=600),
                            env={"QA_BASE_URL": base, "QA_ENV": env.id, **auth_env(_cfg(service))})

    def normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]:
        summary = next((e for e in evidence if e.labels.get("file") == "k6-summary.json"), None)
        if summary is None:
            stderr = next((read(e).decode(errors="replace") for e in evidence if e.labels.get("stream") == "stderr"), "")
            return [ExecutionResult(job_id=job.id, test_id="k6:session", status=StepStatus.ERROR, message=(stderr[-1500:] or f"job {job.status}: {job.status_reason}"),
                                    evidence_ids=[e.id for e in evidence])]
        data = json.loads(read(summary))
        metrics = data.get("metrics", {})
        out: list[ExecutionResult] = []
        checks = metrics.get("checks", {})
        failed_rate = float((metrics.get("http_req_failed") or {}).get("value", 0.0))
        for name, m in metrics.items():
            mm = re.match(r"http_req_duration\{endpoint:([A-Za-z0-9_]+)\}", name)
            if not mm:
                continue
            tag = mm.group(1)
            ep_failed = metrics.get(f"http_req_failed{{endpoint:{tag}}}") or {}
            th = {**(m.get("thresholds") or {}), **{f"failed {k}": v for k, v in (ep_failed.get("thresholds") or {}).items()}}
            p95 = m.get("p(95)")
            if not th:
                out.append(ExecutionResult(job_id=job.id, test_id=f"test:qa_generated/k6-workload.js::{tag}", status=StepStatus.ERROR,
                                           message=f"SLO undefined for {tag}: p95={p95:.1f}ms measured, no threshold to judge (declare an SLO)", evidence_ids=[summary.id]))
                continue
            # k6 summary export: thresholds -> {expression: last_failed}; True means the threshold was breached
            ok = not any(bool(v) for v in th.values())
            out.append(ExecutionResult(job_id=job.id, test_id=f"test:qa_generated/k6-workload.js::{tag}", status=StepStatus.PASS if ok else StepStatus.FAIL,
                                       message=f"p95={p95:.1f}ms thresholds {', '.join(f'{k}:{'BREACHED' if v else 'ok'}' for k, v in th.items())}; "
                                               f"non-2xx/3xx rate {float(ep_failed.get('value', 0.0)):.3f} (all endpoints {failed_rate:.3f})",
                                       evidence_ids=[summary.id]))
        passes, fails = int(checks.get("passes", 0)), int(checks.get("fails", 0))
        out.append(ExecutionResult(job_id=job.id, test_id="test:qa_generated/k6-workload.js::checks", status=StepStatus.PASS if fails == 0 and passes > 0 else StepStatus.FAIL,
                                   message=f"checks {passes} passed, {fails} failed", evidence_ids=[summary.id]))
        return out

    def cleanup(self, job: ExecutionJob) -> ValidationResult:
        return ValidationResult(True)

    def verify_recovery(self, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["load is benign"])


def _cfg(service: dict[str, Any]):
    from plugins._sdk.sut import from_config

    return from_config(service.get("config") or {})
