"""Phase 4 units (no Docker): k6 workload + SLO thresholds, chaos experiment derivation, dependency discovery, verifier for k6/chaos evidence,
ERROR results block gates, security scanner normalization and policy, classifier rules, dependency stubs."""
from __future__ import annotations

import json
from pathlib import Path

from execution.classifier import classify
from execution.verifier import verify
from intelligence.analyzers import python_analyzer as pa
from intelligence.graph.model import NodeType
from intelligence.graph.store import GraphStore
from intelligence.impact import impact
from intelligence.indexer import Indexer
from plugins._sdk.stubs import dependency_env, dependency_services
from plugins.chaos_plugin.plugin import ChaosPlugin, derive_experiments
from plugins.gitleaks_plugin import GitleaksPlugin
from plugins.k6_plugin.plugin import K6Plugin, slo_for
from plugins.semgrep_plugin import SemgrepPlugin
from plugins.trivy_plugin import TrivyPlugin
from qa_core.orchestration.automation_workflow import AutomationOptions
from qa_core.policy_engine import evaluate, load_policies
from qa_core.schemas import Evidence, EvidenceKind, ExecutionJob, ExecutionResult, GateState, StepStatus

ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / "examples" / "ref-app-py"

ENDPOINTS = [
    {"id": "endpoint:GET /health", "method": "GET", "path": "/health", "path_params": [], "body_model": None, "dependencies": []},
    {"id": "endpoint:GET /orders", "method": "GET", "path": "/orders", "path_params": [], "body_model": None, "dependencies": []},
    {"id": "endpoint:POST /checkout", "method": "POST", "path": "/checkout", "path_params": [],
     "body_model": {"name": "OrderCreate", "fields": ["customer_id", "amount_cents"], "field_types": {"customer_id": "str", "amount_cents": "int"}, "field_required": {}},
     "dependencies": ["tax"]},
    {"id": "endpoint:POST /auth/logout", "method": "POST", "path": "/auth/logout", "path_params": [], "body_model": None, "dependencies": []},
    {"id": "endpoint:GET /orders/{id}", "method": "GET", "path": "/orders/{id}", "path_params": ["id"], "body_model": None, "dependencies": []},
]
SLOS = {"default": {"p95_ms": 500, "error_rate": 0.01}, "GET /orders": {"p95_ms": 200}}


def _job(plugin="k6", env=None):
    return ExecutionJob(workspace_id="ws", product_id="p", plugin_id=plugin, environment_id="test-01", env=env or {})


def _ev(job_id, name, payload):
    raw = json.dumps(payload).encode() if not isinstance(payload, bytes) else payload
    ev = Evidence(job_id=job_id, kind=EvidenceKind.REPORT, uri=f"mem://{name}", sha256="0" * 64, size_bytes=len(raw), source="test", labels={"file": name})
    return ev, raw


# -- k6 ------------------------------------------------------------------------------------------------
def test_k6_workload_excludes_session_changing_endpoints_and_applies_slos():
    plan = {"endpoints": ENDPOINTS, "slos": SLOS, "cohorts": [{"id": "enterprise", "user_scale": "large"}, {"id": "smb", "user_scale": "small", "requests_per_s": 3}]}
    b = K6Plugin().generate(plan, {}, "skeleton")
    src = b.files["qa_generated/k6-workload.js"]
    assert "/auth/logout" not in src and "/orders/{id}" not in src and "/checkout" in src
    assert b.tests["test:qa_generated/k6-workload.js::GET__health"]["capability_id"] == "smoke"
    assert b.tests["test:qa_generated/k6-workload.js::GET__orders"]["capability_id"] == "load"
    assert '"http_req_duration{endpoint:GET__orders}": [\n    "p(95)<200"' in src.replace("    ", "    ") or "p(95)<200" in src
    assert "rate<0.01" in src and "p(95)<500" in src
    model = json.loads(b.files["qa_generated/workload-model.json"])
    rates = {s["cohort"]: (s["rate_per_s"], s["assumed"]) for s in model["scenarios"]}
    assert rates["enterprise"] == (10, True) and rates["smb"] == (3.0, False)
    assert K6Plugin().validate(b).ok
    assert slo_for(SLOS, ENDPOINTS[1]) == {"p95_ms": 200.0} and slo_for({}, ENDPOINTS[1]) is None


def test_k6_without_slo_is_noted_and_results_error_not_pass():
    b = K6Plugin().generate({"endpoints": ENDPOINTS, "slos": {}}, {}, "skeleton")
    assert any("BLOCKED" in n for n in b.notes)
    job = _job()
    ev, raw = _ev(job.id, "k6-summary.json", {"metrics": {"checks": {"passes": 10, "fails": 0}, "http_req_failed": {"value": 0.0},
                                                        "http_req_duration{endpoint:GET__orders}": {"p(95)": 12.0}}})
    res = K6Plugin().normalize(job, [ev], lambda e: raw)
    by = {r.test_id.split("::")[-1]: r for r in res}
    assert by["GET__orders"].status == StepStatus.ERROR and "SLO undefined" in by["GET__orders"].message
    assert by["checks"].status == StepStatus.PASS


def test_k6_thresholds_are_last_failed_flags():
    job = _job()
    metrics = {"checks": {"passes": 10, "fails": 0}, "http_req_failed": {"value": 0.0},
               "http_req_duration{endpoint:GET__orders}": {"p(95)": 812.0, "thresholds": {"p(95)<200": True}},
               "http_req_duration{endpoint:GET__health}": {"p(95)": 3.0, "thresholds": {"p(95)<500": False}},
               "http_req_failed{endpoint:GET__health}": {"value": 0.0, "thresholds": {"rate<0.01": False}}}
    ev, raw = _ev(job.id, "k6-summary.json", {"metrics": metrics})
    by = {r.test_id.split("::")[-1]: r for r in K6Plugin().normalize(job, [ev], lambda e: raw)}
    assert by["GET__orders"].status == StepStatus.FAIL and "BREACHED" in by["GET__orders"].message
    assert by["GET__health"].status == StepStatus.PASS
    # verifier backs the k6 results from the same summary and the classifier calls a breach a product defect
    assert verify(by["GET__orders"], [ev], lambda e: raw, "check(r, {})").verdict == "VERIFIED"
    assert verify(by["GET__health"], [ev], lambda e: raw, "check(r, {})").verdict == "VERIFIED"
    assert classify(by["GET__orders"], generated=True, policy_test=True).failure_class.value == "PRODUCT_DEFECT"
    err = ExecutionResult(job_id=job.id, test_id="t", status=StepStatus.ERROR, message="SLO undefined for GET__x: p95=3.0ms measured, no threshold to judge")
    assert classify(err, generated=True, policy_test=True).failure_class.value == "ENVIRONMENT_FAILURE"


# -- chaos ---------------------------------------------------------------------------------------------
def test_chaos_experiments_need_an_env_routed_dependency_and_prefer_reaching_endpoints():
    plan = {"endpoints": ENDPOINTS, "slos": SLOS, "chaos_items": [{"id": "CHA-1", "targets": ["endpoint:GET /orders"], "workload": {"faults": ["reset_peer"]}}],
            "dependencies": [{"name": "tax", "kind": "http", "env": "TAX_SERVICE_URL", "port": 9000, "stub": {"json": {"rate_bps": 800}}},
                             {"name": "legacy", "kind": "http", "port": 9001}]}
    exps = derive_experiments(plan)
    ids = {x["id"] for x in exps}
    assert ids == {"tax_latency", "tax_timeout", "tax_reset_peer"}
    x = next(x for x in exps if x["id"] == "tax_latency")
    assert [e["path"] for e in x["endpoints"]] == ["/checkout"] and x["endpoints_reach_dependency"] and x["endpoints"][0]["body"]["amount_cents"] == 1000
    assert x["hypothesis"]["p95_ms"] == 1500.0 and x["toxic"]["attributes"]["latency"] == 2000
    b = ChaosPlugin().generate(plan, {}, "skeleton")
    assert "chaos:tax_latency::steady_state" in b.tests and "chaos:tax_latency::recovery" in b.tests
    assert ChaosPlugin().validate(b).ok
    script = b.files["qa_generated/chaos-tax_latency.js"]
    assert "/proxies/${proxy}/toxics" in script and "teardown" in script and 'amount_cents\\": 1000' in script
    assert not derive_experiments({**plan, "dependencies": [{"name": "legacy", "port": 9001}]})


def test_chaos_build_job_is_disruptive_with_safety_envelope_and_proxy_routing():
    from qa_core.kernel import build_kernel

    plan = {"endpoints": ENDPOINTS, "slos": SLOS, "dependencies": [{"name": "tax", "kind": "http", "env": "TAX_SERVICE_URL", "port": 9000, "stub": {"json": {}}}],
            "service": {"spec": {"name": "app", "image": "qa-sut:x", "port": 8000, "health_path": "/health", "env": {"REF_APP_SEED": "1"}}, "config": {"kind": "fastapi", "port": 8000}}}
    plugin = ChaosPlugin()
    plugin.image = "qa-k6:test"
    b = plugin.generate(plan, {}, "skeleton")
    import tempfile

    env = build_kernel(Path(tempfile.mkdtemp()) / "k").ctx.environments.get("test-01")
    job = plugin.build_job(b, env, "ws", "p", plan=plan, approval_id="apr_1")
    assert job.safety_class.value == "disruptive" and job.safety is not None and job.safety.proxy_service == "toxiproxy" and job.safety.allowed_targets == ["tax"]
    names = [s.name for s in job.services]
    assert names == ["tax", "toxiproxy", "toxiproxy-setup", "app"], names
    app = job.services[-1]
    assert app.env["TAX_SERVICE_URL"] == "http://toxiproxy:18000" and app.env["REF_APP_SEED"] == "1"
    assert job.services[1].command[:2] == ["-host", "0.0.0.0"]
    prod = build_kernel(Path(tempfile.mkdtemp()) / "k2").ctx.environments.get("prod")
    assert not plugin.dry_run(b, prod).ok


def test_chaos_normalize_reads_k6_and_safety_report():
    job = _job("chaos", env={"QA_EXPERIMENT": "tax_latency"})
    metrics = {"checks": {"passes": 40, "fails": 0}, "http_req_failed{phase:fault}": {"value": 0.0, "thresholds": {"rate<0.05": False}},
               "http_req_duration{phase:fault}": {"p(95)": 2100.0, "thresholds": {"p(95)<1500": True}}}
    ev1, raw1 = _ev(job.id, "k6-summary.json", {"metrics": metrics})
    ev2, raw2 = _ev(job.id, "safety-report.json", {"status": "COMPLETED", "recovery_verified": True, "faults_removed": True, "probes": 12, "unhealthy_probes": 0})
    blobs = {ev1.id: raw1, ev2.id: raw2}
    by = {r.test_id.split("::")[-1]: r for r in ChaosPlugin().normalize(job, [ev1, ev2], lambda e: blobs[e.id])}
    assert by["steady_state"].status == StepStatus.FAIL and "BREACHED" in by["steady_state"].message
    assert by["recovery"].status == StepStatus.PASS
    assert verify(by["steady_state"], [ev1, ev2], lambda e: blobs[e.id], None).verdict == "VERIFIED"
    assert verify(by["recovery"], [ev1, ev2], lambda e: blobs[e.id], None).verdict == "VERIFIED"
    # an aborted experiment: steady state can never be reported as PASS
    ev3, raw3 = _ev(job.id, "safety-report.json", {"status": "ABORTED", "reason": "3 consecutive unhealthy probes", "recovery_verified": True, "faults_removed": True})
    ok_metrics = {"checks": {"passes": 4, "fails": 0}, "http_req_duration{phase:fault}": {"p(95)": 100.0, "thresholds": {"p(95)<1500": False}}}
    ev4, raw4 = _ev(job.id, "k6-summary.json", {"metrics": ok_metrics})
    blobs2 = {ev3.id: raw3, ev4.id: raw4}
    by2 = {r.test_id.split("::")[-1]: r for r in ChaosPlugin().normalize(job, [ev4, ev3], lambda e: blobs2[e.id])}
    assert by2["steady_state"].status == StepStatus.FAIL and "ABORTED" in by2["steady_state"].message
    fake_pass = ExecutionResult(job_id=job.id, test_id="chaos:tax_latency::steady_state", status=StepStatus.PASS)
    assert verify(fake_pass, [ev4, ev3], lambda e: blobs2[e.id], None).verdict == "CONTRADICTED"
    assert classify(by2["steady_state"], generated=True, policy_test=True).failure_class.value == "PRODUCT_DEFECT"


# -- dependency discovery ------------------------------------------------------------------------------
def test_analyzer_discovers_outbound_dependency_and_impact_records_it():
    store = GraphStore(":memory:")
    snap = Indexer(store, REF, "ref-app-py").index()
    deps = {n.name: n for n in store.nodes(snap.id, type=NodeType.DEPENDENCY)}
    assert deps["tax"].attrs["env"] == "TAX_SERVICE_URL" and deps["tax"].attrs["kind"] == "http"
    assert "sqlite_master" not in {n.name for n in store.nodes(snap.id, type=NodeType.TABLE)}
    r = impact(store, snap.id, ["symbol:app.tax.tax_rate_bps"])
    ids = {i.node.id for i in r.impacted}
    assert "dependency:tax" in ids and "endpoint:POST /checkout" in ids
    src = b'import os, requests\ndef f():\n    base = os.getenv("PAYMENTS_HOST")\n    return requests.post(base + "/x", json={}, timeout=2)\n'
    fa = pa.analyze(REF, "svc/pay.py", src)
    dep = [n for n in fa.nodes if n.type == NodeType.DEPENDENCY]
    assert dep and dep[0].name == "payments" and dep[0].attrs["env"] == "PAYMENTS_HOST"


def test_dependency_stubs_and_env_routing():
    deps = [{"name": "tax", "kind": "http", "env": "TAX_SERVICE_URL", "port": 9000, "stub": {"json": {"rate_bps": 800}, "delay_s": 0.1}},
            {"name": "pg", "image": "postgres:16", "port": 5432, "env": "DATABASE_HOST", "kind": "db"}]
    services = dependency_services(deps)
    assert [s.name for s in services] == ["tax", "pg"] and services[0].env["STUB_JSON"] == '{"rate_bps": 800}' and services[1].writable
    assert dependency_env(deps) == {"TAX_SERVICE_URL": "http://tax:9000", "DATABASE_HOST": "pg:5432"}
    assert dependency_env(deps, host_for={"tax": "toxiproxy:18000"})["TAX_SERVICE_URL"] == "http://toxiproxy:18000"


# -- gates ----------------------------------------------------------------------------------------------
def test_error_results_block_gates_instead_of_failing_or_passing(kernel):
    from qa_core.schemas import ExecutionJob as J

    ps = load_policies()
    job = J(workspace_id="ws", product_id="p", plugin_id="hello", capability_ids=["smoke"], environment_id="test-01", command=["noop"], application_build_digest="sha256:b1")
    kernel.submit(job)
    kernel.run(job.id, "local-trusted")
    err = ExecutionResult(job_id=job.id, test_id="smoke.1", status=StepStatus.ERROR, message="SLO undefined for GET__health")
    keys = {kernel.ctx.runner_identity.identity: kernel.ctx.runner_identity.public_key}
    gates = {g.gate_id: g for g in evaluate(ps, matrix=None, results=[err], store=kernel.ctx.evidence, trusted_keys=keys, candidate_build="sha256:b1",
                                            capability_of_job={job.id: ["smoke"]})}
    assert gates["smoke"].state == GateState.BLOCKED and "SLO undefined" in " ".join(gates["smoke"].reasons)


def test_opt_in_execution_flags():
    o = AutomationOptions(enable=["k6"])
    assert o.enabled("k6") and not o.enabled("chaos") and not o.enabled("playwright")
    assert AutomationOptions(enable=["all"]).enabled("chaos") and AutomationOptions(playwright_execute=True).enabled("playwright")


# -- security scanners --------------------------------------------------------------------------------
def test_semgrep_normalize_applies_policy_and_redacts():
    job = _job("semgrep")
    data = {"results": [{"check_id": "qa.python.http-call-without-timeout", "path": "/src/app/tax.py", "start": {"line": 19}, "extra": {"severity": "ERROR", "message": "no timeout"}},
                        {"check_id": "qa.python.debug-enabled", "path": "/src/app/main.py", "start": {"line": 3}, "extra": {"severity": "WARNING", "message": "debug"}}],
            "errors": [], "paths": {"scanned": ["a", "b"]}}
    ev, raw = _ev(job.id, "semgrep.json", data)
    [r] = SemgrepPlugin().normalize(job, [ev], lambda e: raw)
    assert r.test_id == "security:semgrep::sast" and r.status == StepStatus.FAIL and "app/tax.py:19" in r.message and "1 failing finding(s) of 2" in r.message
    assert verify(r, [ev], lambda e: raw, None).verdict in ("UNVERIFIED", "VERIFIED")  # no test-report entry: scanners are backed by their raw report evidence
    b = SemgrepPlugin().generate({"changed_symbols": ["symbol:app.tax.tax_rate_bps"]}, {}, "skeleton")
    assert SemgrepPlugin().validate(b).ok and "security:semgrep::sast" in b.tests


def test_gitleaks_normalize_allowlists_and_fails_on_secrets():
    job = _job("gitleaks")
    data = [{"RuleID": "aws-access-token", "File": "/src/app/auth.py", "StartLine": 2, "Description": "AWS", "Entropy": 3.5, "Secret": "AKIAIOSFODNN7EXAMPLE"},
            {"RuleID": "generic-api-key", "File": "/src/tests/fixtures/sample.env", "StartLine": 1, "Description": "generic", "Entropy": 4.0}]
    ev, raw = _ev(job.id, "gitleaks.json", data)
    [r] = GitleaksPlugin().normalize(job, [ev], lambda e: raw)
    assert r.status == StepStatus.FAIL and "aws-access-token app/auth.py:2" in r.message and "AKIAIOSFODNN7EXAMPLE" not in r.message
    assert "1 failing finding(s) of 2" in r.message  # fixtures path allowlisted by policy
    ev2, raw2 = _ev(job.id, "gitleaks.json", [])
    [ok] = GitleaksPlugin().normalize(job, [ev2], lambda e: raw2)
    assert ok.status == StepStatus.PASS


def test_trivy_normalize_fails_on_high_and_critical():
    job = _job("trivy")
    data = {"Results": [{"Target": "/src/requirements.txt", "Vulnerabilities": [
        {"VulnerabilityID": "CVE-2024-1", "PkgName": "fastapi", "InstalledVersion": "0.1", "FixedVersion": "0.2", "Severity": "HIGH", "Title": "bad"},
        {"VulnerabilityID": "CVE-2024-2", "PkgName": "x", "InstalledVersion": "1", "Severity": "LOW", "Title": "meh"}]},
        {"Target": "Dockerfile", "Misconfigurations": [{"ID": "DS002", "Severity": "HIGH", "Title": "root user"}]}]}
    ev, raw = _ev(job.id, "trivy.json", data)
    [r] = TrivyPlugin().normalize(job, [ev], lambda e: raw)
    assert r.status == StepStatus.FAIL and "CVE-2024-1 fastapi@0.1" in r.message and "(fix: 0.2)" in r.message and "DS002" in r.message
    assert classify(r, generated=True, policy_test=True).failure_class.value in ("PRODUCT_DEFECT", "UNKNOWN")
