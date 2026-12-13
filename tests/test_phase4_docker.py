"""Phase 4 in the real sandbox: the product runs as a service on the job's private network, k6 measures it against declared SLOs,
Toxiproxy degrades a discovered dependency under the Safety Controller, and the lost timeout (scenario s031) is caught by the chaos
experiment while regression tests stay green. Skipped without a Docker daemon."""
from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from intelligence.graph.model import NodeType
from intelligence.service import IntelligenceService
from plugins._sdk.images import docker_available
from qa_core.orchestration import AutomationOptions, run_automation
from qa_core.orchestration.change_workflow import run_change_workflow
from qa_core.schemas import GateState, StepStatus

pytestmark = pytest.mark.skipif(not docker_available(), reason="docker daemon not available")
ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / "examples" / "ref-app-py"
SERVICE = {"kind": "fastapi", "port": 8000, "health_path": "/health", "app": "app.main:app",
           "auth": {"login_path": "/auth/login", "body": {"email": "admin@acme.test", "password": "pw-admin"}, "token_field": "token"},
           "env": {"REF_APP_SEED": "1"}}


@pytest.fixture
def slow_tax_fixture():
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
    svc.set_product_config("fx", "service", SERVICE)
    svc.set_product_config("fx", "slos", {"default": {"p95_ms": 500, "error_rate": 0.01}})
    p = root / "app" / "tax.py"
    p.write_text(p.read_text().replace("timeout=TIMEOUT_S)", "timeout=None)"))
    yield svc
    shutil.rmtree(base, ignore_errors=True)


def test_dependency_discovered_and_chaos_catches_lost_timeout(slow_tax_fixture):
    svc = slow_tax_fixture
    snap = svc.latest("fx")
    deps = {n.name: n for n in svc.store.nodes(snap.id, type=NodeType.DEPENDENCY)}
    assert "tax" in deps and deps["tax"].attrs["env"] == "TAX_SERVICE_URL"
    pkg = run_change_workflow(svc, "fx", "HEAD", None, profile="quick", gateway=None, title="drop tax timeout")
    assert pkg.applicability.get("dependency_failure").classification.value in ("MANDATORY", "RECOMMENDED")
    opts = AutomationOptions(plugins=["k6", "chaos"], enable=["k6", "chaos"], include_regression=False, repair=False, approve_disruptive_by="test-approver",
                             environment_id="test-01")
    rep = run_automation(svc, pkg, opts, gateway=None, progress=print)
    by_id = {r.test_id: r for r in rep.results}
    # k6: measured against the declared SLO, evidence attested
    k6 = [r for r in rep.results if r.test_id.startswith("test:qa_generated/k6-workload.js::")]
    assert k6 and all(r.status in (StepStatus.PASS, StepStatus.FAIL) for r in k6)
    assert all(b.manifest_attested for b in rep.bundles if b.job_id)
    # chaos: latency on the tax dependency breaches the hypothesis because the timeout is gone; recovery verified by the controller
    steady = by_id["chaos:tax_latency::steady_state"]
    assert steady.status == StepStatus.FAIL, steady.message
    assert "BREACHED" in steady.message
    assert by_id["chaos:tax_latency::recovery"].status == StepStatus.PASS, by_id["chaos:tax_latency::recovery"].message
    cls = {c.test_id: c for c in rep.classifications}
    assert cls[steady.test_id].failure_class.value == "PRODUCT_DEFECT"
    gates = {g.gate_id: g for g in rep.gates}
    assert gates["chaos_recovery"].state in (GateState.FAIL, GateState.NOT_APPLICABLE)
    assert rep.release.decision != "RELEASE"


def test_disruptive_job_without_approval_is_rejected(slow_tax_fixture):
    svc = slow_tax_fixture
    pkg = run_change_workflow(svc, "fx", "HEAD", None, profile="quick", gateway=None, title="drop tax timeout")
    opts = AutomationOptions(plugins=["chaos"], enable=["chaos"], include_regression=False, repair=False, environment_id="test-01")
    rep = run_automation(svc, pkg, opts, gateway=None)
    rejected = [r for r in rep.results if r.status == StepStatus.ERROR and "approval required" in r.message]
    assert rejected, [r.message for r in rep.results]
