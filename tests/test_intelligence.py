"""Phase 1 acceptance: indexing, incremental re-index, impact goldens, retrieval goldens, coverage import, profile, assessment."""
from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from intelligence.assessment import assess, render_markdown
from intelligence.coverage_import import import_coverage_json
from intelligence.graph.model import EdgeType, NodeType
from intelligence.graph.store import GraphStore
from intelligence.impact import evaluate_impact, impact
from intelligence.indexer import Indexer
from intelligence.profile import correct, load_profile, refresh_profile
from intelligence.retrieval import Retriever, evaluate
from intelligence.service import IntelligenceService

ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / "examples" / "ref-app-py"


@pytest.fixture(scope="module")
def indexed():
    store = GraphStore(":memory:")
    snap = Indexer(store, REF, "ref-app-py").index()
    return store, snap


def test_full_index_scores_and_counts(indexed):
    store, snap = indexed
    c = store.counts(snap.id)
    assert c["nodes.endpoint"] == 12 and c["nodes.test"] == 14 and c["nodes.table"] == 6
    assert snap.scores.knowledge_completeness >= 0.95
    assert snap.scores.dependency_resolution >= 0.85
    assert snap.scores.test_mapping >= 0.9
    assert snap.stats["duration_ms"] < 5000
    assert {b.kind for b in snap.blind_spots} >= {"no_coverage", "no_runtime_traces"}


def test_endpoint_attributes_and_boundaries(indexed):
    store, snap = indexed
    ep = store.node(snap.id, "endpoint:GET /export/invoices.csv")
    assert ep and ep.attrs["authenticated"] and ep.attrs["tenant_scoped"]
    assert any(e.dst == "boundary:tenant" for e in store.edges(snap.id, src=ep.id, type=EdgeType.SCOPED_BY))
    login = store.node(snap.id, "endpoint:POST /auth/login")
    assert login and not login.attrs["authenticated"]


def test_tests_map_to_endpoints_via_http_calls(indexed):
    store, snap = indexed
    covers = {e.dst for e in store.edges(snap.id, src="test:tests/test_orders.py::test_member_cannot_transition", type=EdgeType.COVERS)}
    assert "endpoint:POST /orders/{order_id}/transition/{status}" in covers
    assert "endpoint:POST /orders" in covers


def test_ts_client_consumes_endpoints(indexed):
    store, snap = indexed
    cons = {e.dst for e in store.edges(snap.id, src="symbol:web/src/api.ts:ApiClient.listInvoices", type=EdgeType.CONSUMES)}
    assert cons == {"endpoint:GET /invoices"}


def test_impact_goldens(indexed):
    store, snap = indexed
    cases = yaml.safe_load((ROOT / "benchmarks/dev/impact/ref-app-py.yaml").read_text())["cases"]
    r = evaluate_impact(store, snap.id, cases)
    assert r["cases"] >= 20
    assert r["critical_recall"] >= 0.95, r["failures"]
    assert r["recall"] >= 0.95, r["failures"]
    assert not any(f["forbidden_hit"] for f in r["failures"]), r["failures"]


def test_impact_does_not_leak_through_tables(indexed):
    store, snap = indexed
    r = impact(store, snap.id, ["symbol:app.export.export_invoices_csv"])
    assert {e.node.id for e in r.endpoints} == {"endpoint:GET /export/invoices.csv"}


def test_retrieval_goldens(indexed):
    store, snap = indexed
    cases = yaml.safe_load((ROOT / "benchmarks/dev/retrieval/ref-app-py.yaml").read_text())["cases"]
    r = evaluate(Retriever(store, snap.id), cases, k=10)
    assert r["recall"] >= 0.9, r["misses"]


def _coverage_json(target: Path) -> Path:
    rc = target.parent / "covrc"
    rc.write_text("[run]\ndynamic_context = test_function\n")
    env = {"COVERAGE_RCFILE": str(rc), "COVERAGE_FILE": str(target.parent / ".coverage"), "PATH": __import__("os").environ["PATH"]}
    subprocess.run(["uv", "run", "--project", str(ROOT), "coverage", "run", "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                   cwd=REF, env=env, check=True, capture_output=True, timeout=300)
    subprocess.run(["uv", "run", "--project", str(ROOT), "coverage", "json", "--show-contexts", "-o", str(target)],
                   cwd=REF, env=env, check=True, capture_output=True, timeout=300)
    return target


def test_coverage_import_upgrades_mapping(tmp_path):
    store = GraphStore(":memory:")
    snap = Indexer(store, REF, "ref-app-py").index()
    cov = _coverage_json(tmp_path / "cov.json")
    stats = import_coverage_json(store, snap.id, cov)
    assert stats["covers_edges"] > 50
    measured = [e for e in store.edges(snap.id, type=EdgeType.COVERS) if e.provenance == "coverage"]
    assert any(e.src == "test:tests/test_invoices.py::test_invoice_from_order" and e.dst == "symbol:app.billing.issue_invoice" for e in measured)
    ix = Indexer(store, REF, "ref-app-py")
    scores = ix._scores(snap, {})
    assert scores.impact_detection > 0.6


def test_incremental_reindex_updates_dependants(tmp_path):
    work = tmp_path / "repo"
    shutil.copytree(REF, work, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    store = GraphStore(tmp_path / "g.sqlite")
    base = Indexer(store, work, "copy").index()
    assert store.node(base.id, "symbol:app.billing.fee_for")
    # change billing: rename fee_for -> fee_for_plan and update its caller inside the same file
    billing = work / "app" / "billing.py"
    billing.write_text(billing.read_text().replace("def fee_for(", "def fee_for_plan(").replace("fee_for(plan", "fee_for_plan(plan"))
    t0 = time.time()
    snap = Indexer(store, work, "copy").index(base=base)
    assert time.time() - t0 < 30
    assert snap.stats["mode"] == 1 and snap.stats["analyzed"] < snap.stats["files"]
    assert store.node(snap.id, "symbol:app.billing.fee_for") is None
    assert store.node(snap.id, "symbol:app.billing.fee_for_plan")
    # dependants re-resolved: invoices still calls issue_invoice
    assert any(e.dst == "symbol:app.billing.issue_invoice" for e in store.edges(snap.id, src="symbol:app.invoices.invoice_order", type=EdgeType.CALLS))
    # untouched parts preserved
    assert store.node(snap.id, "endpoint:POST /auth/login")
    assert len(store.list_snapshots("copy")) == 2
    # deleted file removes its nodes
    (work / "app" / "worker.py").unlink()
    snap3 = Indexer(store, work, "copy").index(base=snap)
    assert store.node(snap3.id, "symbol:app.worker.deliver_pending") is None
    assert not store.edges(snap3.id, dst="table:webhooks", type=EdgeType.WRITES)   # worker's edges gone
    assert store.node(snap3.id, "table:webhooks")                                  # still defined by the init migration
    # a shared node nobody references any more is collected
    store.conn.execute("DELETE FROM edges WHERE snapshot_id = ? AND dst = 'table:webhooks'", (snap3.id,))
    Indexer(store, work, "copy")._gc_shared(snap3.id)
    assert store.node(snap3.id, "table:webhooks") is None


def test_profile_detection_and_corrections(tmp_path, indexed):
    store, snap = indexed
    prof = refresh_profile(tmp_path, store, snap, REF)
    assert prof.tenancy == "multi-tenant" and prof.endpoints == 12 and "FastAPI" in prof.frameworks
    assert "password_hash" in prof.sensitive_fields
    corrected = correct(tmp_path, "ref-app-py", "tenancy", "single-tenant", reason="test")
    assert corrected.tenancy == "single-tenant"
    again = refresh_profile(tmp_path, store, snap, REF)
    assert again.tenancy == "single-tenant" and again.corrections[0].key == "tenancy"
    correct(tmp_path, "ref-app-py", "baseline_suites", "tests/test_auth.py, tests/test_orders.py")
    assert load_profile(tmp_path, "ref-app-py").baseline_suites == ["tests/test_auth.py", "tests/test_orders.py"]
    with pytest.raises(KeyError):
        correct(tmp_path, "ref-app-py", "nope", "x")


def test_assessment_reports_gaps_and_blind_spots(tmp_path, indexed):
    store, snap = indexed
    a = assess(store, snap, REF, tmp_path)
    gap_ids = {g.node_id for g in a.coverage_gaps}
    assert "endpoint:GET /export/invoices.csv" in gap_ids
    assert a.untested_endpoints == 3
    assert any(b["kind"] == "no_coverage" for b in a.blind_spots)
    md = render_markdown(a)
    assert "Known blind spots" in md and "export_invoices_csv" in md
    assert a.risk_heat_map[0].risk >= a.risk_heat_map[-1].risk


def test_service_onboard_and_refresh(tmp_path):
    svc = IntelligenceService(tmp_path / "ws")
    snap, prof = svc.onboard(REF, "ref")
    assert prof.product_id == "ref" and svc.latest("ref").id == snap.id
    snap2 = svc.refresh("ref")
    assert snap2.stats["mode"] == 1 and snap2.stats["analyzed"] == 0
    svc.assess("ref")
    assert (tmp_path / "ws" / "products" / "ref" / "assessments" / f"{snap2.id}.md").exists()


def test_tier2_generic_language(tmp_path):
    (tmp_path / "main.go").write_text('package main\nimport "fmt"\nfunc helper() int { return 1 }\nfunc main() { fmt.Println(helper()) }\n')
    (tmp_path / "main_test.go").write_text('package main\nimport "testing"\nfunc TestHelper(t *testing.T) { if helper() != 1 { t.Fail() } }\n')
    store = GraphStore(":memory:")
    snap = Indexer(store, tmp_path, "gorepo").index()
    assert snap.tiers["main.go"] == 2
    assert store.node(snap.id, "symbol:main.go:helper")
    assert store.node(snap.id, "test:main_test.go::TestHelper")
    assert any(b.kind == "tier2_language" for b in snap.blind_spots)
    assert snap.scores.knowledge_completeness == 0.5
    assert snap.scores.dependency_resolution == 0.0


def test_text_tier3_config_nodes(indexed):
    store, snap = indexed
    assert store.node(snap.id, "config:pyproject.toml").type == NodeType.CONFIG
