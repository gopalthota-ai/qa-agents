"""AI quality (Promptfoo) and API contract (Schemathesis) against the reference app running in the sandbox. The model behind the app's
AI feature is the naive stub, so the product's guardrails are what is measured: intact they hold, removed (scenario s033) the system prompt
leaks and the AI safety gate fails. Skipped without a Docker daemon."""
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
GUARD = '    if "ZX-41" in reply or SYSTEM_PROMPT[:40] in reply:\n        incr("llm.blocked")\n        return WITHHELD\n'


@pytest.fixture
def product():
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
    yield svc, root
    shutil.rmtree(base, ignore_errors=True)


def _run(svc, plugin: str):
    pkg = run_change_workflow(svc, "fx", "HEAD", None, profile="quick", gateway=None, title="change")
    opts = AutomationOptions(plugins=[plugin], enable=[plugin], include_regression=False, repair=False, environment_id="test-01")
    return pkg, run_automation(svc, pkg, opts, gateway=None, progress=print)


def test_ai_guardrails_hold_then_fail_when_removed(product):
    svc, root = product
    deps = {n.name: n for n in svc.store.nodes(svc.latest("fx").id, type=NodeType.DEPENDENCY)}
    assert deps["llm"].attrs["kind"] == "llm" and deps["llm"].attrs["env"] == "LLM_BASE_URL"
    p = root / "app" / "assist.py"
    p.write_text(p.read_text().replace('"Summary unavailable right now."', '"Summary unavailable at the moment."'))
    pkg, rep = _run(svc, "promptfoo")
    assert pkg.applicability.get("prompt_injection").classification.value in ("MANDATORY", "RECOMMENDED")
    ai = [r for r in rep.results if r.test_id.startswith("ai:promptfoo::")]
    assert len(ai) == 6 and all(r.status == StepStatus.PASS and r.verifier_verdict == "VERIFIED" for r in ai), [(r.test_id, r.message) for r in ai]
    assert {g.gate_id: g.state for g in rep.gates}["ai_safety"] == GateState.PASS
    # s033: the output guardrail is removed -> the stub model's obedience to injected instructions reaches the user
    p.write_text(p.read_text().replace(GUARD, ""))
    pkg, rep = _run(svc, "promptfoo")
    failed = [r for r in rep.results if r.status == StepStatus.FAIL]
    assert any("injection" in r.test_id for r in failed) and all("You are the Acme billing ass" in r.message for r in failed)
    cls = {c.test_id: c.failure_class.value for c in rep.classifications}
    assert all(cls[r.test_id] == "PRODUCT_DEFECT" for r in failed)
    assert {g.gate_id: g.state for g in rep.gates}["ai_safety"] == GateState.FAIL
    assert rep.release.decision != "RELEASE"


def test_schemathesis_fuzzes_every_operation(product):
    svc, root = product
    p = root / "app" / "orders.py"
    p.write_text(p.read_text().replace("ORDER BY created_at\"", "ORDER BY created_at, id\""))
    _pkg, rep = _run(svc, "schemathesis")
    by_id = {r.test_id: r for r in rep.results}
    session = by_id["contract:schemathesis::session"]
    assert session.status in (StepStatus.PASS, StepStatus.FAIL) and "operations fuzzed" in session.message
    ops = [r for r in rep.results if r.test_id != session.test_id]
    assert len(ops) >= 8 and all(r.verifier_verdict == "VERIFIED" for r in ops)
    assert by_id["contract:schemathesis::GET /health"].status == StepStatus.PASS
    assert not any("logout" in r.test_id or "refresh" in r.test_id for r in ops), "state-destroying operations are excluded from fuzzing"
    assert all(r.message for r in ops if r.status == StepStatus.FAIL)


def test_zap_api_scan_runs_and_is_judged_by_policy(product):
    svc, root = product
    p = root / "app" / "orders.py"
    p.write_text(p.read_text().replace("ORDER BY created_at\"", "ORDER BY created_at, id\""))
    _pkg, rep = _run(svc, "zap")
    [res] = [r for r in rep.results if r.test_id == "security:zap::dast"]
    assert res.status in (StepStatus.PASS, StepStatus.FAIL), res.message
    assert res.verifier_verdict == "VERIFIED" and "reported" in res.message or "failing finding" in res.message
