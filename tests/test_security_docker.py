"""Security scanners in the real sandbox (offline): SAST catches the lost timeout, gitleaks and trivy catch committed secrets; results are
verified against the raw reports, attested, classified as product defects and the security gate fails. Skipped without Docker."""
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
def leaky_secrets_fixture():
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
    p = root / "app" / "tax.py"
    p.write_text(p.read_text().replace("timeout=TIMEOUT_S)", "timeout=None)"))
    (root / "app" / "settings.py").write_text('"""Settings."""\nSTRIPE_KEY = "sk_live_51H8xk2eZvKYlo2C0000000000000000000000000000000"\n')
    yield svc
    shutil.rmtree(base, ignore_errors=True)


def test_scanners_find_seeded_secret_and_missing_timeout(leaky_secrets_fixture):
    svc = leaky_secrets_fixture
    pkg = run_change_workflow(svc, "fx", "HEAD", None, profile="quick", gateway=None, title="settings + tax timeout")
    rep = run_automation(svc, pkg, AutomationOptions(plugins=["semgrep", "gitleaks", "trivy"], include_regression=False, repair=False), gateway=None)
    by = {r.test_id: r for r in rep.results}
    sast, secrets, sca = by["security:semgrep::sast"], by["security:gitleaks::secrets_scanning"], by["security:trivy::sca"]
    assert sast.status == StepStatus.FAIL and "http-call-without-timeout app/tax.py" in sast.message and sast.verifier_verdict == "VERIFIED"
    assert secrets.status == StepStatus.FAIL and "stripe" in secrets.message and "sk_live" not in secrets.message and secrets.verifier_verdict == "VERIFIED"
    assert sca.status == StepStatus.FAIL and sca.verifier_verdict == "VERIFIED"
    assert all(b.manifest_attested and b.job_status == "SUCCEEDED" for b in rep.bundles)
    assert {c.failure_class.value for c in rep.classifications} == {"PRODUCT_DEFECT"}
    assert {d.severity for d in rep.defects if "secrets" in d.title} == {"S1"}
    gates = {g.gate_id: g for g in rep.gates}
    assert gates["security_scan"].state == GateState.FAIL and rep.release.decision == "BLOCKED"
