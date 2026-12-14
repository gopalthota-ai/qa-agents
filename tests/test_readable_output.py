"""Output that people read: model-written test cases carry registry capability ids, and the product overview
describes the product's current code, not a past commit indexed for a change analysis."""
from __future__ import annotations

from agents.roles import CASE_CAPABILITIES, case_capability
from intelligence.graph.model import Snapshot
from intelligence.graph.store import GraphStore
from qa_core.registry import load_registry


def test_model_case_capabilities_map_to_registry_ids():
    ids = {c.id for c in load_registry().capabilities}
    assert set(CASE_CAPABILITIES) <= ids
    assert case_capability("idempotency", "anything") == "idempotency"
    assert case_capability("auth", "Backfill twice does not duplicate monitors") == "idempotency"
    assert case_capability("auth", "Concurrent autoseed requests for the same project") == "concurrency"
    assert case_capability("auth", "Non-admin user is forbidden from backfill") == "authorization"
    assert case_capability("auth", "Search fails gracefully when Reddit errors") == "negative"
    assert case_capability("auth", "Autoseed respects the maximum keyword limit") == "boundary"
    assert case_capability("auth", "Admin list includes plan and usage data") == "integration"
    assert case_capability("", "GET /api/admin/users returns users") == "api"


def test_latest_snapshot_ignores_past_commits_indexed_for_change_analysis(tmp_path):
    store = GraphStore(tmp_path / "g.db")
    current = Snapshot(id="snap_main", product_id="p", branch="main", sha="aaa", analyzer_version="x", analyzed_at="2026-01-01T00:00:00+00:00")
    past = Snapshot(id="snap_ref", product_id="p", branch="ref:abc^1", sha="bbb", analyzer_version="x", analyzed_at="2026-01-02T00:00:00+00:00")
    store.save_snapshot(current)
    store.save_snapshot(past)
    assert store.latest_snapshot("p").id == "snap_main"
    assert store.latest_snapshot("p", "ref:abc^1").id == "snap_ref"
