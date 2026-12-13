"""Migration execution in the sandbox (scenario s002): the changed migration drops a column; forward migration on seeded data passes,
the downgrade cannot restore the column, so `rollback` fails with verified evidence and the migration gate fails. Skipped without Docker."""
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
def drop_column_fixture():
    base = ROOT / "tests" / ".tmp-docker-ws" / uuid.uuid4().hex
    root = base / "fx"
    shutil.copytree(REF, root, ignore=shutil.ignore_patterns("__pycache__", "node_modules", ".pytest_cache", ".venv"))
    g = ["git", "-C", str(root), "-c", "user.email=t@qa", "-c", "user.name=t"]
    subprocess.run([*g, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*g, "add", "-A"], check=True)
    subprocess.run([*g, "commit", "-q", "-m", "base"], check=True)
    ws = base / "ws"
    ws.mkdir()
    shutil.copy(ROOT / "examples" / "cohorts" / "cohorts.example.yaml", ws / "cohorts.yaml")
    svc = IntelligenceService(ws)
    svc.onboard(root, product_id="fx")
    svc.set_product_config("fx", "migrations", {"seed": "python -c \"import os; os.environ['REF_APP_SEED']='1'; import app.main\""})
    p = root / "migrations" / "0002_orders_legacy_status.py"
    p.write_text(p.read_text().replace('    conn.execute("UPDATE orders SET status = COALESCE(status, legacy_status)")',
                                       '    conn.execute("UPDATE orders SET status = COALESCE(status, legacy_status)")\n    conn.execute("ALTER TABLE orders DROP COLUMN legacy_status")'))
    yield svc
    shutil.rmtree(base, ignore_errors=True)


def test_irreversible_migration_fails_rollback_with_verified_evidence(drop_column_fixture):
    svc = drop_column_fixture
    pkg = run_change_workflow(svc, "fx", "HEAD", None, profile="quick", gateway=None, title="drop legacy_status")
    assert pkg.applicability.get("data_migration").classification.value == "MANDATORY"
    rep = run_automation(svc, pkg, AutomationOptions(plugins=["migration"], include_regression=False, repair=False), gateway=None)
    by = {r.test_id: r for r in rep.results}
    dm, rb = by["migration:plain::data_migration"], by["migration:plain::rollback"]
    assert dm.status == StepStatus.PASS and dm.verifier_verdict == "VERIFIED" and "seeded data" in dm.message
    assert rb.status == StepStatus.FAIL and rb.verifier_verdict == "VERIFIED" and "no such column: legacy_status" in rb.message
    assert {c.test_id: c.failure_class.value for c in rep.classifications}[rb.test_id] == "PRODUCT_DEFECT"
    assert any(d.severity == "S2" and "rollback" in d.title for d in rep.defects)
    gates = {g.gate_id: g for g in rep.gates}
    assert gates["migration"].state == GateState.FAIL and rep.release.decision == "BLOCKED"
    assert all(b.manifest_attested for b in rep.bundles if b.job_id)
