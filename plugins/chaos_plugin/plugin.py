"""Chaos & resilience plugin (Toxiproxy). Experiments come from the Phase 2 chaos plan and the product's declared dependencies:
a dependency is fronted by Toxiproxy on the job's private network, a toxic (latency, timeout, connection reset) is injected while
k6 exercises the impacted endpoints, then the toxic is removed and recovery is observed. The independent Safety Controller watches
the product's health the whole time and aborts, resets every toxic and verifies recovery on its own. DISRUPTIVE: needs an
approval with expiry and a non-production environment that allows it; production execution is refused in code."""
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
from plugins._sdk.images import ensure_pulled
from plugins._sdk.stubs import dependency_env, dependency_services
from plugins._sdk.sut import auth_env, from_config
from plugins.k6_plugin.plugin import sample_json
from qa_core.schemas import (
    Environment,
    Evidence,
    ExecutionJob,
    ExecutionResult,
    ResourceQuota,
    SafetyClass,
    SafetyEnvelope,
    ServiceSpec,
    StepStatus,
)

TOXIPROXY_IMAGE = "ghcr.io/shopify/toxiproxy:2.9.0"
K6_IMAGE = "grafana/k6:0.55.0"
TOXICS = {
    "latency": {"type": "latency", "attributes": {"latency": 2000, "jitter": 200}},
    "timeout": {"type": "timeout", "attributes": {"timeout": 0}},
    "reset_peer": {"type": "reset_peer", "attributes": {"timeout": 0}},
    "bandwidth": {"type": "bandwidth", "attributes": {"rate": 8}},
}
EXPERIMENT_S = 15
PROXY_BASE_PORT = 18000


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:40]


def derive_experiments(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """One experiment per (dependency the product can be pointed at, planned fault). A dependency is usable when the product reaches it
    through an environment variable (`env`), so the sandbox can route it through Toxiproxy. Endpoints are those whose handlers reach
    the dependency (graph), else the chaos plan's targets, else a few impacted endpoints. Faults default to latency and timeout; the
    hypothesis budget is 3x the p95 SLO (fallbacks and timeouts must keep the endpoint inside it while the dependency is degraded)."""
    deps = [d for d in (plan.get("dependencies") or []) if d.get("env") and d.get("kind", "http") in ("http", "tcp", "db", "cache", "queue", "service")]
    items = plan.get("chaos_items") or []
    slos = plan.get("slos") or {}
    default_slo = (slos.get("default") or {}) if isinstance(slos, dict) else {}
    eps = [e for e in plan.get("endpoints", []) if e["method"] in ("GET", "POST") and not e.get("path_params")]
    impacted = {n for it in items for n in it.get("targets", [])}
    faults = sorted({f for it in items for f in (it.get("workload") or {}).get("faults", [])} | {"latency", "timeout"})
    out = []
    for i, d in enumerate(deps):
        reach = [e for e in eps if d["name"] in (e.get("dependencies") or [])]
        chosen = reach or [e for e in eps if e["id"] in impacted] or eps[:3]
        for f in faults:
            if f not in TOXICS:
                continue
            p95_budget = float(default_slo.get("p95_ms", 500)) * 3
            out.append({"id": f"{_slug(d['name'])}_{f}", "dependency": d["name"], "dependency_port": int(d.get("port", 9000)), "proxy_port": PROXY_BASE_PORT + i,
                        "assumed": bool(d.get("assumed")), "toxic": TOXICS[f], "fault": f, "duration_s": EXPERIMENT_S,
                        "endpoints": [{"method": e["method"], "path": e["path"], "id": e["id"], "body": sample_json(e.get("body_model")) if e["method"] == "POST" else None}
                                      for e in chosen],
                        "endpoints_reach_dependency": bool(reach),
                        "hypothesis": {"max_error_rate": 0.05, "p95_ms": p95_budget, "recovery_s": 30, "slo_declared": bool(default_slo)},
                        "source_items": [it.get("id") for it in items if d["name"].lower() in json.dumps(it).lower()][:3]})
    return out


class ChaosPlugin:
    meta = PluginMeta(id="chaos", version="0.1.0", api_version="0.1", capabilities=["chaos_experiment", "dependency_failure", "retry_timeout", "recovery", "circuit_breaker"],
                      domains=["C"], permissions=PermissionManifest(safety_class=SafetyClass.DISRUPTIVE, env_classes=["local", "test", "staging"]), first_party=True,
                      image=K6_IMAGE)

    def __init__(self) -> None:
        self.image: str | None = None

    def health_check(self) -> Health:
        return Health(docker_available(), "docker available" if docker_available() else "docker unavailable: planning only")

    def check_compatibility(self, ctx: dict[str, Any]) -> ValidationResult:
        return ValidationResult(True)

    def estimate_resources(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {"cpus": 1.5, "memory_mb": 1024, "timeout_s": 600}

    def discover(self, repo: Path) -> Detection:
        return Detection(present=True, notes=["chaos needs declared dependencies (`qa product service <id> --set dependencies=[...]`); none means nothing to degrade"])

    def prepare(self, env: Environment, plan: dict[str, Any]) -> ValidationResult:
        if not docker_available():
            return ValidationResult(False, ["docker unavailable"])
        try:
            self.image = ensure_image("k6", f"FROM {K6_IMAGE}\n", {}, audit=plan.get("audit"))
            ensure_pulled(TOXIPROXY_IMAGE, audit=plan.get("audit"))
        except Exception as e:  # noqa: BLE001
            return ValidationResult(False, [str(e)[:1500]])
        return ValidationResult(True, [f"image {self.image}; proxy {TOXIPROXY_IMAGE}"])

    def generate(self, plan: dict[str, Any], conventions: dict[str, Any], mode: str) -> Bundle:
        exps = derive_experiments(plan)
        if not exps:
            return Bundle(files={}, mode=mode, notes=["no declared dependency to degrade; experiments stay planning-level"])
        files: dict[str, str] = {"qa_generated/chaos-experiments.json": json.dumps(exps, indent=2)}
        tests: dict[str, dict[str, Any]] = {}
        for x in exps:
            files[f"qa_generated/chaos-{x['id']}.js"] = self._script(x)
            tests[f"chaos:{x['id']}::steady_state"] = {"case_id": None, "capability_id": "chaos_experiment", "node_ids": [e["id"] for e in x["endpoints"]], "policy": True, "experiment": x["id"]}
            tests[f"chaos:{x['id']}::recovery"] = {"case_id": None, "capability_id": "recovery", "node_ids": [e["id"] for e in x["endpoints"]], "policy": True, "experiment": x["id"]}
        return Bundle(files=files, mode=mode, tests=tests, notes=[f"{len(exps)} experiments: " + ", ".join(x["id"] for x in exps)])

    def _script(self, x: dict[str, Any]) -> str:
        calls = "\n".join(f'    {{ const r = http.get(`${{base}}{e["path"]}`, {{ headers, tags: {{ phase: "fault" }} }}); check(r, {{ "{e["method"]} {e["path"]} ok under fault": (res) => res.status < 500 }}); }}'
                          if e["method"] == "GET" else
                          f'    {{ const r = http.post(`${{base}}{e["path"]}`, {json.dumps(json.dumps(e.get("body") or {}))}, {{ headers: {{ ...headers, "Content-Type": "application/json" }}, tags: {{ phase: "fault" }} }}); check(r, {{ "{e["method"]} {e["path"]} ok under fault": (res) => res.status < 500 }}); }}'
                          for e in x["endpoints"])
        return f'''// Generated by qa-agents (chaos plugin). qa-trace: capability=chaos_experiment experiment={x["id"]} nodes={",".join(e["id"] for e in x["endpoints"])}
import http from "k6/http";
import {{ check, sleep }} from "k6";

const base = __ENV.QA_BASE_URL;
const toxi = __ENV.QA_TOXIPROXY_URL;
const proxy = {json.dumps(x["dependency"])};
export const options = {{
  scenarios: {{ fault: {{ executor: "constant-vus", vus: 3, duration: "{x["duration_s"]}s", exec: "underFault" }} }},
  thresholds: {{ "http_req_failed{{phase:fault}}": ["rate<{x["hypothesis"]["max_error_rate"]}"], "http_req_duration{{phase:fault}}": ["p(95)<{int(x["hypothesis"]["p95_ms"])}"], "checks": ["rate>0.95"] }},
}};

export function setup() {{
  // the proxy already exists (created before the product started); inject the fault
  const t = http.post(`${{toxi}}/proxies/${{proxy}}/toxics`, JSON.stringify({{ name: "qa_fault", type: {json.dumps(x["toxic"]["type"])}, stream: "downstream", toxicity: 1.0, attributes: {json.dumps(x["toxic"]["attributes"])} }}), {{ headers: {{ "Content-Type": "application/json" }} }});
  check(t, {{ "toxic injected": (r) => r.status === 200 || r.status === 201 }});
  let headers = {{}};
  const path = __ENV.QA_AUTH_LOGIN_PATH;
  if (path) {{
    const r = http.post(`${{base}}${{path}}`, __ENV.QA_AUTH_BODY || "{{}}", {{ headers: {{ "Content-Type": "application/json" }} }});
    const token = r.json(__ENV.QA_AUTH_TOKEN_FIELD || "token");
    headers = {{ [__ENV.QA_AUTH_HEADER_NAME || "Authorization"]: (__ENV.QA_AUTH_HEADER_FORMAT || "Bearer {{token}}").replace("{{token}}", token) }};
  }}
  return {{ headers }};
}}

export function underFault(data) {{
  const headers = data.headers;
{calls}
  sleep(0.1);
}}

export function teardown(data) {{
  const d = http.del(`${{toxi}}/proxies/${{proxy}}/toxics/qa_fault`);
  check(d, {{ "toxic removed": (r) => r.status === 204 || r.status === 200 || r.status === 404 }});
  // recovery observation: the Safety Controller verifies this independently; here it is recorded as evidence
  let ok = 0;
  for (let i = 0; i < 5; i++) {{ const r = http.get(`${{base}}{x["endpoints"][0]["path"] if x["endpoints"] else "/"}`, {{ headers: data.headers, tags: {{ phase: "recovery" }} }}); if (r.status < 500) ok++; sleep(0.5); }}
  check(ok, {{ "recovered after fault removal": (n) => n >= 4 }});
}}

export default function (data) {{ underFault(data); }}
'''

    def validate(self, bundle: Bundle) -> ValidationResult:
        bad = [p for p, s in bundle.files.items() if p.endswith(".js") and ("toxics" not in s or s.count("{") != s.count("}"))]
        return ValidationResult(not bad, [f"{p}: malformed" for p in bad])

    def dry_run(self, bundle: Bundle, env: Environment) -> ValidationResult:
        if env.env_class.value == "prod":
            return ValidationResult(False, ["production chaos execution is disabled in code (MVP/V1); planning only"])
        return ValidationResult(True, [f"{len([t for t in bundle.tests if t.endswith('steady_state')])} disruptive experiments; approval with expiry required"])

    def build_job(self, bundle: Bundle, env: Environment, workspace_id: str, product_id: str, *, repo_root: Path | None = None, plan: dict[str, Any] | None = None,
                  experiment: dict[str, Any] | None = None, approval_id: str | None = None, **_: Any) -> ExecutionJob:
        if not self.image:
            raise RuntimeError("call prepare() first")
        plan = plan or {}
        exps = json.loads(bundle.files.get("qa_generated/chaos-experiments.json", "[]"))
        x = experiment or (exps[0] if exps else None)
        if x is None:
            raise RuntimeError("no experiment to run")
        service = plan.get("service") or {}
        spec = ServiceSpec.model_validate(service["spec"]) if service.get("spec") else None
        if spec is None:
            raise RuntimeError("chaos needs the product running as a sandbox service")
        deps_cfg = plan.get("dependencies") or []
        deps = dependency_services(deps_cfg)
        # toxiproxy binds to localhost by default; it must listen on the network interface the product and k6 reach
        toxiproxy = ServiceSpec(name="toxiproxy", image=TOXIPROXY_IMAGE, command=["-host", "0.0.0.0", "-port", "8474"], port=8474, health_path="/version", cpus=0.5, memory_mb=256)
        # create the proxy before the product starts so the product's dependency URL already points at it
        create = json.dumps({"name": x["dependency"], "listen": f"0.0.0.0:{x['proxy_port']}", "upstream": f"{x['dependency']}:{x['dependency_port']}", "enabled": True})
        setup = ServiceSpec(name="toxiproxy-setup", image="alpine:3.20", oneshot=True, port=0,
                            command=["sh", "-c", f"wget -q -O- --header='Content-Type: application/json' --post-data='{create}' http://toxiproxy:8474/proxies"])
        app = spec.model_copy(update={"env": {**spec.env, **dependency_env(deps_cfg, host_for={x["dependency"]: f"toxiproxy:{x['proxy_port']}"})}})
        base = f"http://{app.name}:{app.port}"
        sf = SafetyEnvelope(max_duration_s=x["duration_s"] + 90, grace_s=30, health_service=app.name, health_path=app.health_path or "/", health_interval_s=2.0,
                            max_consecutive_unhealthy=5, recovery_probes=3, recovery_timeout_s=60, proxy_service="toxiproxy", allowed_targets=[x["dependency"]], max_affected=1)
        return ExecutionJob(workspace_id=workspace_id, product_id=product_id, plugin_id=self.meta.id, capability_ids=["chaos_experiment", "recovery", "dependency_failure"],
                            safety_class=SafetyClass.DISRUPTIVE, safety=sf, approval_id=approval_id, environment_id=env.id, image=self.image,
                            inputs={f"generated/{p}": c for p, c in bundle.files.items()},
                            command=["run", "--summary-export=/work/k6-summary.json", "--quiet", f"/work/generated/qa_generated/chaos-{x['id']}.js"],
                            services=[*deps, toxiproxy, setup, app], quota=ResourceQuota(cpus=1.0, memory_mb=512, timeout_s=x["duration_s"] + 240),
                            env={"QA_BASE_URL": base, "QA_TOXIPROXY_URL": "http://toxiproxy:8474", "QA_EXPERIMENT": x["id"], "QA_ENV": env.id,
                                 **auth_env(from_config(service.get("config") or {}))})

    def normalize(self, job: ExecutionJob, evidence: list[Evidence], read: Any) -> list[ExecutionResult]:
        xid = job.env.get("QA_EXPERIMENT", "experiment")
        summary = next((e for e in evidence if e.labels.get("file") == "k6-summary.json"), None)
        safety = next((e for e in evidence if e.labels.get("file") == "safety-report.json"), None)
        out: list[ExecutionResult] = []
        srep = json.loads(read(safety)) if safety else None
        if summary is None:
            stderr = next((read(e).decode(errors="replace") for e in evidence if e.labels.get("stream") == "stderr"), "")
            out.append(ExecutionResult(job_id=job.id, test_id=f"chaos:{xid}::steady_state", status=StepStatus.ERROR,
                                       message=(f"aborted by safety controller: {srep['reason']}" if srep and srep.get("status") != "COMPLETED" else stderr[-1500:] or f"job {job.status}"),
                                       evidence_ids=[e.id for e in evidence]))
        else:
            data = json.loads(read(summary))
            metrics = data.get("metrics", {})
            th_all = {k: v.get("thresholds") for k, v in metrics.items() if v.get("thresholds")}
            ok = not any(bool(failed) for ths in th_all.values() for failed in ths.values())   # k6 export: expression -> last_failed
            checks = metrics.get("checks", {})
            dur = metrics.get("http_req_duration{phase:fault}", {})
            msg = (f"under fault: p95={dur.get('p(95)', 0):.0f}ms http_req_failed={float((metrics.get('http_req_failed{phase:fault}') or {}).get('value', 0)):.3f} "
                   f"checks {int(checks.get('passes', 0))}/{int(checks.get('passes', 0)) + int(checks.get('fails', 0))}; thresholds "
                   + ", ".join(f"{k}:{'BREACHED' if any(v.values()) else 'ok'}" for k, v in th_all.items()))
            if srep and srep.get("status") != "COMPLETED":
                ok, msg = False, f"safety controller {srep['status']}: {srep['reason']}; " + msg
            out.append(ExecutionResult(job_id=job.id, test_id=f"chaos:{xid}::steady_state", status=StepStatus.PASS if ok else StepStatus.FAIL, message=msg,
                                       evidence_ids=[summary.id, *([safety.id] if safety else [])]))
        if srep is None:
            out.append(ExecutionResult(job_id=job.id, test_id=f"chaos:{xid}::recovery", status=StepStatus.ERROR, message="no safety controller report: recovery unverified",
                                       evidence_ids=[e.id for e in evidence]))
        else:
            rec = bool(srep.get("recovery_verified"))
            out.append(ExecutionResult(job_id=job.id, test_id=f"chaos:{xid}::recovery", status=StepStatus.PASS if rec else StepStatus.FAIL,
                                       message=f"safety controller {srep['status']}: faults removed={srep.get('faults_removed')} recovery verified={rec} "
                                               f"({srep.get('probes')} probes, {srep.get('unhealthy_probes')} unhealthy)", evidence_ids=[safety.id]))
        return out

    def cleanup(self, job: ExecutionJob) -> ValidationResult:
        return ValidationResult(True, ["toxics are reset by the Safety Controller on every exit path"])

    def verify_recovery(self, env: Environment) -> ValidationResult:
        return ValidationResult(True, ["recovery is verified per experiment by the Safety Controller"])
