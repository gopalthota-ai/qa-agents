"""MVP end-to-end in the real sandbox: seeded cross-tenant leak -> generated test fails -> PRODUCT_DEFECT (S1) -> gates FAIL -> BLOCKED.
Skipped without a Docker daemon. The work area lives under the repository because Docker Desktop does not share pytest's temp dir."""
from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from intelligence.service import IntelligenceService
from plugins._sdk.images import docker_available
from qa_core.orchestration import AutomationOptions, run_automation
from qa_core.orchestration.change_workflow import run_change_workflow
from qa_core.schemas import GateState, StepStatus

pytestmark = pytest.mark.skipif(not docker_available(), reason="docker daemon not available")
ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / "examples" / "ref-app-py"


@pytest.fixture
def leaky_fixture():
    base = Path(__file__).resolve().parent / ".tmp-docker-ws" / uuid.uuid4().hex
    root = base / "fx"
    shutil.copytree(REF, root, ignore=shutil.ignore_patterns("__pycache__", "node_modules", ".pytest_cache"))
    g = ["git", "-C", str(root), "-c", "user.email=t@qa", "-c", "user.name=t"]
    subprocess.run([*g, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*g, "add", "-A"], check=True)
    subprocess.run([*g, "commit", "-q", "-m", "base"], check=True)
    ws = base / "ws"
    ws.mkdir()
    shutil.copy(ROOT / "examples" / "cohorts" / "cohorts.example.yaml", ws / "cohorts.yaml")
    svc = IntelligenceService(ws)
    svc.onboard(root, product_id="fx")
    p = root / "app" / "export.py"
    p.write_text(p.read_text().replace('FROM invoices WHERE tenant_id = ?", (tenant_id,))', 'FROM invoices", ())'))
    yield svc
    shutil.rmtree(base, ignore_errors=True)


def test_seeded_tenant_leak_is_executed_detected_and_blocks_release(leaky_fixture):
    svc = leaky_fixture
    pkg = run_change_workflow(svc, "fx", "HEAD", None, profile="quick", gateway=None, title="remove tenant filter in export")
    assert pkg.applicability.get("tenant_isolation").classification.value == "MANDATORY"
    rep = run_automation(svc, pkg, AutomationOptions(plugins=["pytest"], repair=False), gateway=None)
    by_id = {r.test_id.split("::")[-1]: r for r in rep.results}
    iso = by_id["test_get_export_invoices_csv_tenant_isolation"]
    assert iso.status == StepStatus.FAIL and iso.verifier_verdict == "VERIFIED" and "rows visible to both tenants" in iso.message
    assert "Bearer" not in iso.message.replace("Bearer [REDACTED]", "") or "[REDACTED]" in iso.message
    cls = {c.test_id: c for c in rep.classifications}[iso.test_id]
    assert cls.failure_class.value == "PRODUCT_DEFECT"
    assert rep.defects and rep.defects[0].severity == "S1" and "tenant_isolation" in rep.defects[0].capability_ids
    assert any("app.export.export_invoices_csv" in s for s in rep.defects[0].changed_symbols)
    gates = {g.gate_id: g for g in rep.gates}
    assert gates["tenant_isolation"].state == GateState.FAIL and rep.release.decision == "BLOCKED"
    assert all(b.manifest_attested for b in rep.bundles if b.job_id)
    assert rep.metrics["compile_rate"] == 1.0 and rep.metrics["execution_rate"] == 1.0
    # existing suite ran alongside (regression selection) and passed
    assert any(r.test_id.startswith("test:tests/test_orders.py") and r.status == StepStatus.PASS for r in rep.results)
    assert rep.test_edits, "generated tests are proposed as TestEdits, never written to the repository directly"
