"""Delivery governance without Docker: real attested evidence is produced through the kernel's manual runner, bound to builds of a git
history; release assessment judges it per candidate (fresh, carried, stale, incompatible, untrusted), waivers and the defect ledger feed the
gates, and every decision replays to the same result."""
from __future__ import annotations

import json
import shutil
import subprocess
import uuid
from datetime import timedelta
from pathlib import Path

import pytest

from execution.defect_store import DefectError, DefectStore
from intelligence.service import IntelligenceService
from qa_core.governance import WaiverError, WaiverStore, assess_release, replay, write_release
from qa_core.governance.release import load_release
from qa_core.kernel.bootstrap import build_kernel
from qa_core.policy_engine import load_policies
from qa_core.schemas import (
    Defect,
    ExecutionJob,
    ExecutionReport,
    ExecutionResult,
    GateState,
    StepStatus,
    Waiver,
)
from qa_core.schemas.common import now

ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / "examples" / "ref-app-py"
SMOKE = "test:qa_generated/smoke::health"
ORDERS = "test:tests/test_orders.py::test_create_and_list_orders"
AUTH = "test:tests/test_auth.py::test_login_ok"
SCAN = ("security:gitleaks::secrets_scanning", "PASS", ["secrets_scanning"], [])
TENANCY = ("test:qa_generated/test_tenancy_matrix.py::orders_other_tenant", "PASS", ["tenant_isolation"], ["endpoint:GET /orders"])
LOAD = ("test:qa_generated/k6-workload.js::GET /orders", "PASS", ["load"], ["endpoint:GET /orders"])


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=t@qa", "-c", "user.name=t", *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def product(tmp_path):
    root = tmp_path / "fx"
    shutil.copytree(REF, root, ignore=shutil.ignore_patterns("__pycache__", "node_modules", ".pytest_cache", ".venv", "uv.lock"))
    git(root, "init", "-q", "-b", "main"); git(root, "add", "-A"); git(root, "commit", "-q", "-m", "A")
    ws = tmp_path / "ws"; ws.mkdir()
    shutil.copy(ROOT / "examples" / "cohorts" / "cohorts.example.yaml", ws / "cohorts.yaml")
    svc = IntelligenceService(ws)
    svc.onboard(root, product_id="fx")
    return svc, root


def record(svc, sha: str, results: list[tuple[str, str, list[str], list[str]]], verdict: str = "VERIFIED", attest: bool = True) -> str:
    """One kernel job (manual runner) bound to `sha`, with attested evidence; its results written as an execution report."""
    kernel = build_kernel(svc.workspace / "kernel", with_docker=False)
    job = ExecutionJob(workspace_id="ws", product_id="fx", plugin_id="pytest", environment_id="test-01", capability_ids=sorted({c for r in results for c in r[2]}))
    job.application_build_digest = sha
    kernel.submit(job)
    stage = kernel.ctx.runners["manual"].staging_root / job.id
    stage.mkdir(parents=True)
    (stage / "results.json").write_text(json.dumps([{"test": t, "status": s} for t, s, _c, _n in results]))
    if attest:
        kernel.run(job.id, "manual", "0.1.0")
    rep = ExecutionReport(product_id="fx", package_run_id=None, environment_id="test-01", profile="quick", mode="skeleton",
                          results=[ExecutionResult(job_id=job.id, test_id=t, status=StepStatus(s), verifier_verdict=verdict, capability_ids=caps, node_ids=nodes)
                                   for t, s, caps, nodes in results])
    out = svc.workspace / "products" / "fx" / "executions"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{rep.id}.json").write_text(rep.model_dump_json())
    return job.id


def gates(rec):
    return {g.gate_id: g.state for g in rec.gates}


def test_release_judges_fresh_carried_stale_and_replays(product):
    svc, root = product
    a = git(root, "rev-parse", "HEAD")
    record(svc, a, [(SMOKE, "PASS", ["smoke"], ["endpoint:GET /health"]), (ORDERS, "PASS", ["regression"], [ORDERS]), (AUTH, "PASS", ["regression"], [AUTH])])
    # B: documentation only -> everything carries forward, positive control releases
    (root / "README.md").write_text((root / "README.md").read_text() + "\nRelease notes.\n"); git(root, "commit", "-qam", "B docs")
    rec = assess_release(svc, "fx", "HEAD", since_ref="HEAD~1")
    rows = {e.test_id: e for e in rec.evidence if e.used}
    assert rows[SMOKE].freshness == "FRESH" and "carried forward" in rows[SMOKE].reason
    # even a docs-only delta selects the baseline suite and the security gate applies: missing evidence holds the release
    assert rec.decision == "HOLD" and gates(rec)["security_scan"] == GateState.NOT_RUN
    record(svc, a, [SCAN] + [(t, "PASS", ["regression"], [t]) for t in rec.required_tests])
    rec = assess_release(svc, "fx", "HEAD", since_ref="HEAD~1")
    assert rec.decision == "RELEASE", rec.required_actions
    write_release(rec, svc.workspace)
    ok, again, diffs = replay(svc, load_release(svc.workspace, "fx", rec.id))
    assert ok and again.digest == rec.digest, diffs
    # C: list_orders changes -> smoke (product-wide) and the orders test are stale, the auth test carries forward
    p = root / "app" / "orders.py"
    p.write_text(p.read_text().replace("ORDER BY created_at\"", "ORDER BY created_at, id\"")); git(root, "commit", "-qam", "C orders")
    c = git(root, "rev-parse", "HEAD")
    rec = assess_release(svc, "fx", "HEAD", since_ref="HEAD~1")
    rows = {e.test_id: e for e in rec.evidence if e.used}
    assert rows[SMOKE].freshness == "STALE" and "product-wide" in rows[SMOKE].reason
    assert rows[ORDERS].freshness == "STALE" and rows[AUTH].freshness == "FRESH"
    assert ORDERS in rec.required_tests
    assert gates(rec)["smoke"] == GateState.BLOCKED and gates(rec)["regression_mandatory"] == GateState.BLOCKED
    assert rec.decision == "HOLD"
    # re-run smoke and the selected regression on C -> release
    assert {"tenant_isolation", "performance_slo"} <= {g for g, st in gates(rec).items() if st == GateState.NOT_RUN}, "the change makes them applicable"
    record(svc, c, [(SMOKE, "PASS", ["smoke"], ["endpoint:GET /health"]), SCAN, TENANCY, LOAD]
           + [(t, "PASS", ["regression"], [t]) for t in rec.required_tests])
    rec2 = assess_release(svc, "fx", "HEAD", since_ref="HEAD~1")
    assert rec2.decision == "RELEASE", rec2.required_actions
    assert {e.test_id: e.freshness for e in rec2.evidence if e.used}[ORDERS] == "FRESH"
    # tampering with the stored evidence is detected by replay
    write_release(rec2, svc.workspace)
    for f in (svc.workspace / "products" / "fx" / "executions").glob("exec_*.json"):
        rep = ExecutionReport.model_validate_json(f.read_text())
        if any(r.test_id == ORDERS and r.job_id in {e.job_id for e in rec2.evidence if e.used} for r in rep.results):
            f.unlink()
    ok, _again, diffs = replay(svc, load_release(svc.workspace, "fx", rec2.id))
    assert not ok and diffs


def test_incompatible_untrusted_and_contradicted_evidence_never_releases(product):
    svc, root = product
    a = git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-q", "-b", "side")
    (root / "app" / "flags.py").write_text((root / "app" / "flags.py").read_text() + "\n# side branch\n"); git(root, "commit", "-qam", "side")
    side = git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-q", "main")
    (root / "README.md").write_text("docs\n"); git(root, "commit", "-qam", "docs")
    record(svc, side, [(SMOKE, "PASS", ["smoke"], ["endpoint:GET /health"])])
    rec = assess_release(svc, "fx", "HEAD", since_ref=a)
    assert {e.test_id: e.freshness for e in rec.evidence}[SMOKE] == "INCOMPATIBLE" and rec.decision != "RELEASE"
    record(svc, a, [(SMOKE, "PASS", ["smoke"], ["endpoint:GET /health"])], attest=False)
    rec = assess_release(svc, "fx", "HEAD", since_ref=a)
    assert "UNTRUSTED" in {e.freshness for e in rec.evidence} and rec.decision != "RELEASE"
    record(svc, a, [(SMOKE, "PASS", ["smoke"], ["endpoint:GET /health"])], verdict="CONTRADICTED")
    rec = assess_release(svc, "fx", "HEAD", since_ref=a)
    assert gates(rec)["smoke"] in (GateState.BLOCKED, GateState.NOT_RUN) and rec.decision != "RELEASE"
    assert any("CONTRADICTED" in r for g in rec.gates for r in g.reasons)


def test_waiver_rules_and_waived_release(product):
    svc, root = product
    ws = WaiverStore(svc.workspace, load_policies())
    base = {"owner": "dana", "reason": "orders ordering verified manually in staging", "approved_by": "lee"}
    with pytest.raises(WaiverError, match="expiry"):
        ws.grant(gate_id="regression_mandatory", expires_at=None, **base)
    with pytest.raises(WaiverError, match="not waivable"):
        ws.grant(gate_id="smoke", expires_at=now() + timedelta(days=1), **base)
    with pytest.raises(WaiverError, match="past"):
        ws.grant(gate_id="regression_mandatory", expires_at=now() - timedelta(minutes=1), **base)
    with pytest.raises(WaiverError, match="maximum"):
        ws.grant(gate_id="regression_mandatory", expires_at=now() + timedelta(days=90), **base)
    with pytest.raises(WaiverError, match="other than the owner"):
        ws.grant(gate_id="regression_mandatory", expires_at=now() + timedelta(days=1), owner="lee", reason=base["reason"], approved_by="lee")
    p = root / "app" / "orders.py"
    p.write_text(p.read_text().replace("ORDER BY created_at\"", "ORDER BY created_at, id\"")); git(root, "commit", "-qam", "C orders")
    c = git(root, "rev-parse", "HEAD")
    record(svc, c, [(SMOKE, "PASS", ["smoke"], ["endpoint:GET /health"]), SCAN, TENANCY, LOAD])
    assert assess_release(svc, "fx", "HEAD", since_ref="HEAD~1").decision == "HOLD"
    w = ws.grant(gate_id="regression_mandatory", expires_at=now() + timedelta(hours=4), product_id="fx", **base)
    rec = assess_release(svc, "fx", "HEAD", since_ref="HEAD~1")
    assert gates(rec)["regression_mandatory"] == GateState.WAIVED and rec.decision == "RELEASE"
    # an expired waiver no longer counts; replay at the original instant still reproduces the waived decision
    write_release(rec, svc.workspace)
    ws.revoke(w.id, by="lee", reason="window closed")
    assert assess_release(svc, "fx", "HEAD", since_ref="HEAD~1").decision == "HOLD"
    ok, _again, diffs = replay(svc, load_release(svc.workspace, "fx", rec.id))
    assert ok, diffs
    expired = Waiver(gate_id="regression_mandatory", owner="dana", reason="x" * 12, approved_by="lee", expires_at=now() - timedelta(seconds=1))
    assert not expired.is_valid()


def test_defect_lifecycle_feeds_release_pack(product):
    svc, root = product
    store = DefectStore(svc.workspace)
    d = Defect(product_id="fx", title="[S1] tenant_isolation: export leaks", severity="S1", test_ids=["test:x"], dedupe_key="k1")
    rep = ExecutionReport(product_id="fx", package_run_id=None, environment_id="test-01", profile="quick", mode="skeleton", defects=[d])
    assert store.ingest(rep) == ([d.id], [])
    again = ExecutionReport(product_id="fx", package_run_id=None, environment_id="test-01", profile="quick", mode="skeleton",
                            defects=[d.model_copy(update={"id": "def_other"})])
    assert store.ingest(again) == ([], [d.id]) and len(store.get(d.id).occurrences) == 1
    with pytest.raises(DefectError, match="not allowed"):
        store.transition(d.id, "filed", by="lee")
    a = git(root, "rev-parse", "HEAD")
    (root / "README.md").write_text("docs\n"); git(root, "commit", "-qam", "docs")
    first = assess_release(svc, "fx", "HEAD", since_ref="HEAD~1", packs=["release"])
    record(svc, a, [(SMOKE, "PASS", ["smoke"], ["endpoint:GET /health"]), SCAN] + [(t, "PASS", ["regression"], [t]) for t in first.required_tests])
    rec = assess_release(svc, "fx", "HEAD", since_ref="HEAD~1", packs=["release"])
    assert gates(rec)["no_open_critical_defects"] == GateState.FAIL and rec.decision == "BLOCKED"
    for to in ("approved", "fix_proposed", "verified", "closed"):
        store.transition(d.id, to, by="lee")
    rec = assess_release(svc, "fx", "HEAD", since_ref="HEAD~1", packs=["release"])
    assert gates(rec)["no_open_critical_defects"] == GateState.PASS and rec.decision == "RELEASE", rec.required_actions
    assert [h["to"] for h in store.get(d.id).history] == ["draft", "approved", "fix_proposed", "verified", "closed"]


def test_unknown_pack_is_refused():
    with pytest.raises(ValueError, match="unknown policy pack"):
        load_policies(packs=["nope"])
    assert uuid  # keep import used
