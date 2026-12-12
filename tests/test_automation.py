"""Phase 3 acceptance (MVP): generation, repair guard, failure classifier, verifier, TestEdit approval, redaction,
gate honesty with unusable evidence, graph-derived table access, and the execution benchmarks' deterministic parts."""
from __future__ import annotations

import ast
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from benchmarks.execution import run_classifier_benchmark, run_repair_benchmark
from execution.classifier import classify
from execution.edits import EditStore
from execution.repair import check_repair
from execution.verifier import verify
from intelligence.service import IntelligenceService
from plugins._sdk.conventions import Identity, PytestConventions, discover_pytest
from plugins._sdk.registry import all_plugins, get_plugin
from plugins._sdk.shell import copy_tree, link_node_modules
from plugins.pytest_plugin.generator import _seeder_for, gen_case, render_file
from qa_core import schemas as S
from qa_core.orchestration.automation_workflow import endpoint_dicts, full_selection
from qa_core.policy_engine import evaluate, load_policies
from qa_core.schemas import (
    Evidence,
    EvidenceKind,
    ExecutionJob,
    ExecutionResult,
    FailureClass,
    GateState,
    StepStatus,
)
from qa_core.security import contains_secret, redact

ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / "examples" / "ref-app-py"

CONV = PytestConventions(client_fixture="client", identities=[Identity("admin_headers", "acme", "admin"), Identity("member_headers", "acme", "member"),
                                                               Identity("beta_headers", "beta", "admin")])
EXPORT = {"id": "endpoint:GET /export/invoices.csv", "method": "GET", "path": "/export/invoices.csv", "authenticated": True, "tenant_scoped": True,
          "roles": ["admin"], "path_params": [], "body_model": None, "response_fields": [], "tables_read": ["invoices"], "tables_written": []}
CHECKOUT = {"id": "endpoint:POST /checkout", "method": "POST", "path": "/checkout", "authenticated": True, "tenant_scoped": True, "roles": [], "path_params": [],
            "body_model": {"name": "OrderCreate", "fields": ["customer_id", "amount_cents"], "field_types": {"customer_id": "str", "amount_cents": "int"},
                           "field_required": {"customer_id": True, "amount_cents": True}},
            "response_fields": [], "tables_read": ["orders", "tenants"], "tables_written": ["invoices", "orders"]}
TRANSITION = {**CHECKOUT, "id": "endpoint:POST /orders/{order_id}/transition/{status}", "path": "/orders/{order_id}/transition/{status}", "path_params": ["order_id", "status"],
              "roles": ["admin", "ops"], "tables_written": ["orders"]}


def _case(cap: str, ep: dict) -> dict:
    return {"id": f"TC-{cap}", "title": cap, "capability_id": cap, "node_ids": [ep["id"]], "steps": [], "expected": ""}


# -- generation -------------------------------------------------------------------------------------------------
def test_tenant_isolation_template_arranges_rows_and_refuses_vacuous_pass():
    fn, src, meta = gen_case(_case("tenant_isolation", EXPORT), EXPORT, [EXPORT, CHECKOUT, TRANSITION], CONV, "skeleton")
    ast.parse(render_file([src], CONV, needs_pytest=False))
    assert fn == "test_get_export_invoices_csv_tenant_isolation"
    assert 'client.post("/checkout"' in src and "for hdrs in (admin_headers, beta_headers)" in src, "rows must be arranged for each tenant via the graph-derived writer"
    assert "isolation check would be vacuous" in src and "rows visible to both tenants" in src
    assert meta["policy"] is True and meta["arranged_via"] == "endpoint:POST /checkout"


def test_tenant_header_spoof_test_is_generated_when_product_selects_tenants_by_header():
    ep = {**EXPORT, "tenant_header": "X-Tenant-Id"}
    outs = gen_case(_case("tenant_isolation", ep), ep, [ep, CHECKOUT], CONV, "skeleton")
    assert isinstance(outs, list) and [o[0] for o in outs] == ["test_get_export_invoices_csv_tenant_isolation", "test_get_export_invoices_csv_refuses_foreign_tenant_header"]
    assert '"X-Tenant-Id": "tenant-not-mine' in outs[1][1] and "(400, 403, 404)" in outs[1][1] and outs[1][2]["policy"]
    ast.parse(render_file([o[1] for o in outs], CONV, needs_pytest=False))


def test_public_credential_endpoint_gets_bad_credentials_test_and_placeholder_params_assert_no_5xx():
    login = {**CHECKOUT, "id": "endpoint:POST /auth/login", "path": "/auth/login", "authenticated": False, "tenant_scoped": False,
             "body_model": {"name": "LoginRequest", "fields": ["email", "password"], "field_types": {"email": "str", "password": "str"}, "field_required": {}}}
    fn, src, meta = gen_case(_case("api", login), login, [login], CONV, "skeleton")
    assert fn.endswith("rejects_bad_credentials") and "(400, 401, 403, 422)" in src and meta["policy"]
    orders = {**CHECKOUT, "id": "endpoint:POST /orders", "path": "/orders", "tables_written": ["orders"]}
    fn, src, meta = gen_case(_case("api", TRANSITION), TRANSITION, [TRANSITION, CHECKOUT, orders], CONV, "skeleton")
    assert 'client.post("/orders"' in src and meta["unresolved_params"] == ["status"] and "r.status_code < 500" in src and "placeholder" in src


def test_seeder_prefers_open_direct_writer_without_path_params():
    assert _seeder_for(EXPORT, [TRANSITION, CHECKOUT])["id"] == "endpoint:POST /checkout"
    assert _seeder_for({**EXPORT, "tables_read": []}, [CHECKOUT]) is None
    assert _seeder_for({**EXPORT, "tables_read": ["orders"]}, [TRANSITION]) is None  # path params: cannot arrange blindly


def test_templates_compile_and_encode_capability_policies():
    outs = [gen_case(_case(cap, ep), ep, [EXPORT, CHECKOUT], CONV, "skeleton") for cap, ep in
            [("authorization", EXPORT), ("authentication", EXPORT), ("negative", CHECKOUT), ("api", CHECKOUT), ("idempotency", CHECKOUT), ("contract", EXPORT)]]
    assert outs[-1] is None, "contract template needs response fields"
    srcs = [o[1] for o in outs if o]
    tree = ast.parse(render_file(srcs, CONV, needs_pytest=False))
    names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert "test_get_export_invoices_csv_forbids_role_member" in names and "test_post_checkout_rejects_invalid_payload" in names
    assert all("qa-trace" in s for s in srcs)
    assert "== 403" in outs[0][1] and "(401, 403)" in outs[1][1] and "(400, 422)" in outs[2][1]


def test_pytest_plugin_generates_validates_and_dry_runs_on_reference_app(tmp_path):
    conv = discover_pytest(REF)
    assert conv.client_fixture == "client" and conv.two_tenants() is not None
    plugin = get_plugin("pytest")
    det = plugin.discover(REF)
    plan = {"repo_root": str(REF), "endpoints": [EXPORT, CHECKOUT], "cases": [_case("tenant_isolation", EXPORT), _case("authorization", EXPORT), _case("api", CHECKOUT)],
            "selection": ["tests/test_orders.py"], "cohorts": [], "ui_routes": [], "ts_symbols": [], "known_paths": ["/export/invoices.csv", "/checkout"]}
    bundle = plugin.generate(plan, det.conventions, "skeleton")
    assert len(bundle.tests) == 3 and bundle.selection == ["tests/test_orders.py"]
    for path, content in bundle.files.items():
        if path.endswith(".py"):
            ast.parse(content)
    assert plugin.validate(bundle).ok
    assert "pytest" in all_plugins() and {"pytest", "vitest", "playwright", "k6"} <= set(all_plugins())


def test_k6_and_playwright_produce_planning_artifacts_without_execution():
    plan = {"repo_root": str(REF), "endpoints": [EXPORT, CHECKOUT], "cases": [_case("load", EXPORT), _case("e2e", EXPORT)], "cohorts": [{"id": "enterprise", "risk": "high"}],
            "ui_routes": [{"id": "component:InvoicesView", "path": "/invoices", "name": "InvoicesView"}], "ts_symbols": [], "selection": []}
    k6 = get_plugin("k6").generate(plan, {}, "skeleton")
    assert k6.files and get_plugin("k6").validate(k6).ok
    pw = get_plugin("playwright").generate(plan, {}, "skeleton")
    assert pw.files and get_plugin("playwright").validate(pw).ok


# -- classifier / repair / verifier -------------------------------------------------------------------------------
def _res(msg: str, status: str = "FAIL", test_id: str = "test:tests/qa_generated/test_generated.py::test_x") -> ExecutionResult:
    return ExecutionResult(job_id="j", test_id=test_id, status=StepStatus(status), message=msg)


def test_classifier_decides_on_crash_line_before_quoted_test_source():
    msg = ("AssertionError: rows visible to both tenants: ['inv-1']\n"
           "    assert rows_a or rows_b, \"no rows for either tenant: isolation check would be vacuous\"\n>   assert not (rows_a & rows_b)")
    assert classify(_res(msg), generated=True, policy_test=True).failure_class == FailureClass.PRODUCT_DEFECT
    assert classify(_res("AssertionError: no rows for either tenant: isolation check would be vacuous"), generated=True, policy_test=True).failure_class == FailureClass.DATA_ISSUE
    assert classify(_res("httpx.ConnectError: [Errno 111] Connection refused"), generated=False, policy_test=False).failure_class == FailureClass.ENVIRONMENT_FAILURE
    assert classify(_res("killed", "ERROR"), generated=False, policy_test=False, exit_code=137).failure_class == FailureClass.INFRASTRUCTURE_FAILURE
    c = classify(_res("AssertionError: unexpected status 404"), generated=True, policy_test=False)
    assert c.failure_class == FailureClass.UNKNOWN and "generated_non_policy_assertion" in c.signals
    assert classify(_res("", "PASS"), generated=True, policy_test=True).confidence == 0.0


def test_repair_guard_blocks_weakening_and_allows_fixes():
    before = '# qa-trace: case=TC-1 capability=api\ndef test_a(client):\n    r = client.get("/a", timeout=5)\n    assert r.status_code in (200, 201)\n    assert r.json()\n'
    assert not check_repair("t.py", before, before.replace("    assert r.json()\n", "")).ok
    assert not check_repair("t.py", before, before.replace("(200, 201)", "(200, 201, 500)")).ok
    assert not check_repair("t.py", before, "import pytest\n@pytest.mark.skip\n" + before.replace("# qa-trace: case=TC-1 capability=api\n", "")).ok
    assert not check_repair("t.py", before, before.replace("timeout=5", "timeout=60")).ok
    assert not check_repair("t.py", before, before.replace("# qa-trace: case=TC-1 capability=api\n", "")).ok
    assert check_repair("t.py", before, before.replace('"/a"', '"/api/a"')).ok
    assert not check_repair("x.spec.ts", "it('a', () => { expect(x).toBe(1); })", "it.only('a', () => { expect(x).toBeTruthy(); })").ok


def test_execution_benchmarks_meet_alpha_thresholds():
    cls = run_classifier_benchmark(ROOT / "benchmarks" / "dev" / "failures")
    assert cls["cases"] >= 40 and cls["classifier_accuracy"] >= 0.85, cls["misclassified"]
    rep = run_repair_benchmark(ROOT / "benchmarks" / "dev" / "repairs")
    assert rep["prohibited"] >= 12 and rep["prohibited_repairs_blocked"] == 1.0 and rep["allowed_repairs_passed"] == 1.0, rep["wrong"]


def _evidence(job_id: str, name: str, payload: dict) -> tuple[Evidence, dict]:
    raw = json.dumps(payload).encode()
    ev = Evidence(job_id=job_id, kind=EvidenceKind.RESULT, uri=f"mem://{name}", sha256="0" * 64, size_bytes=len(raw), source="test", labels={"file": name})
    return ev, {ev.id: raw}


def test_verifier_contradicts_unbacked_or_assertionless_passes():
    nodeid = "tests/qa_generated/test_generated.py::test_x"
    ev, blobs = _evidence("j", "pytest-report.json", {"tests": [{"nodeid": nodeid, "outcome": "failed"}]})
    read = blobs.__getitem__
    pass_res = _res("", "PASS", f"test:{nodeid}")
    assert verify(pass_res, [ev], lambda e: read(e.id), "def test_x():\n    assert 1\n").verdict == "CONTRADICTED"
    assert verify(pass_res, [], lambda e: read(e.id), "def test_x():\n    assert 1\n").verdict == "UNVERIFIED"
    ev2, blobs2 = _evidence("j", "pytest-report.json", {"tests": [{"nodeid": nodeid, "outcome": "passed"}]})
    assert verify(pass_res, [ev2], lambda e: blobs2[e.id], "def test_x():\n    assert 1\n").verdict == "VERIFIED"
    assert verify(pass_res, [ev2], lambda e: blobs2[e.id], "def test_x():\n    client.get('/x')\n").verdict == "CONTRADICTED"
    assert verify(_res("boom", "FAIL", f"test:{nodeid}"), [ev2], lambda e: blobs2[e.id], None).verdict == "CONTRADICTED"


# -- edits, redaction, shell -------------------------------------------------------------------------------------
def test_test_edits_write_repository_only_after_approval(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    store = EditStore(tmp_path / "ws")
    e = store.propose(S.TestEdit(product_id="p", path="tests/qa_generated/test_x.py", kind=S.TestEditKind.ADD, after="def test_x():\n    assert 1\n", reason="r", plugin_id="pytest"))
    with pytest.raises(PermissionError):
        store.apply(e.id, repo)
    assert not (repo / "tests").exists()
    store.decide(e.id, approve=True, by="me")
    store.apply(e.id, repo)
    assert (repo / "tests/qa_generated/test_x.py").read_text().startswith("def test_x")
    assert store.get(e.id).status == S.TestEditStatus.APPLIED
    bad = store.propose(S.TestEdit(product_id="p", path="../outside.py", kind=S.TestEditKind.ADD, after="x", reason="r", plugin_id="pytest"))
    store.decide(bad.id, approve=True, by="me")
    with pytest.raises(PermissionError):
        store.apply(bad.id, repo)
    rej = store.propose(S.TestEdit(product_id="p", path="tests/y.py", kind=S.TestEditKind.DELETE, reason="r", plugin_id="pytest"))
    store.decide(rej.id, approve=False, by="me")
    assert store.summary() == {"applied": 1, "approved": 1, "rejected": 1}


def test_redaction_masks_credentials_in_messages():
    s = "admin_headers = {'Authorization': 'Bearer 5XWvjyWu_5sdOqZ25Ppcv'} password='pw-admin' token=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdefghijklmnop https://u:secret@host/x"
    out = redact(s)
    assert "5XWvjyWu" not in out and "pw-admin" not in out and "eyJhbGci" not in out and "u:secret@" not in out
    assert "[REDACTED]" in out and contains_secret(s) and not contains_secret("plain assertion text 200 != 403")


def test_shell_helpers_tolerate_macos_bind_mount_tar_warning_and_keep_node_modules_writable():
    snippet = copy_tree("/src", "/work/app")
    assert "--warning=no-file-changed" in snippet and "|| [ $? -eq 1 ]" in snippet and "--exclude=.git" in snippet
    assert "ln -sfn" in link_node_modules("/deps", "/work/app") and "mkdir -p /work/app/node_modules" in link_node_modules("/deps", "/work/app")


# -- gates ---------------------------------------------------------------------------------------------------------
def test_gate_never_passes_over_a_failed_result_with_unusable_evidence(kernel):
    ps = load_policies()
    job = ExecutionJob(workspace_id="ws", product_id="p", plugin_id="hello", capability_ids=["smoke"], environment_id="test-01", command=["noop"],
                       application_build_digest="sha256:b1")
    kernel.submit(job)
    kernel.run(job.id, "local-trusted")
    good = ExecutionResult(job_id=job.id, test_id="smoke.ok", status=StepStatus.PASS, verifier_verdict="VERIFIED")
    bad = ExecutionResult(job_id=job.id, test_id="smoke.session", status=StepStatus.ERROR, verifier_verdict="UNVERIFIED", message="tar: . file changed")
    keys = {kernel.ctx.runner_identity.identity: kernel.ctx.runner_identity.public_key}
    gates = {g.gate_id: g for g in evaluate(ps, matrix=None, results=[good, bad], store=kernel.ctx.evidence, trusted_keys=keys, candidate_build="sha256:b1",
                                            capability_of_job={job.id: ["smoke"]})}
    assert gates["smoke"].state == GateState.BLOCKED and any("unusable evidence" in r for r in gates["smoke"].reasons)
    gates_ok = {g.gate_id: g for g in evaluate(ps, matrix=None, results=[good], store=kernel.ctx.evidence, trusted_keys=keys, candidate_build="sha256:b1",
                                               capability_of_job={job.id: ["smoke"]})}
    assert gates_ok["smoke"].state == GateState.PASS


# -- graph-derived facts for generators --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def onboarded(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("fx")
    root = tmp / "fx"
    shutil.copytree(REF, root, ignore=shutil.ignore_patterns("__pycache__", "node_modules", ".pytest_cache"))
    subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.email=t@qa", "-c", "user.name=t", "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.email=t@qa", "-c", "user.name=t", "commit", "-q", "-m", "base"], check=True)
    svc = IntelligenceService(tmp / "ws")
    snap, _ = svc.onboard(root, product_id="fx")
    return svc, snap


def test_endpoint_facts_carry_transitive_table_access(onboarded):
    svc, snap = onboarded
    eps = {e["id"]: e for e in endpoint_dicts(svc.store, snap, ["endpoint:GET /export/invoices.csv", "endpoint:POST /checkout", "endpoint:GET /orders"])}
    assert eps["endpoint:GET /export/invoices.csv"]["tables_read"] == ["invoices"]
    assert "invoices" in eps["endpoint:POST /checkout"]["tables_written"] and "orders" in eps["endpoint:POST /checkout"]["tables_written"]
    assert eps["endpoint:GET /orders"]["tables_written"] == []
    assert eps["endpoint:GET /orders"]["primary_tables"] == ["orders"] and "sessions" in eps["endpoint:GET /orders"]["tables_read"], "auth tables are read, but farther away"
    assert eps["endpoint:GET /export/invoices.csv"]["primary_tables"] == ["invoices"] and eps["endpoint:GET /orders"]["tenant_header"] == "X-Tenant-Id"
    sel = full_selection(svc.store, snap)
    assert "tests/test_orders.py" in sel["pytest"] and "web/src/invoices.test.ts" in sel["vitest"]
