"""Continuous workflow: flakiness from attested history, quarantine proposals, selection calibration and tuning of the per-product sample
rate (the change workflow then samples more excluded tests)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

import qa_core.orchestration.automation_workflow as aw
from intelligence.service import IntelligenceService
from qa_core.orchestration.change_workflow import run_change_workflow
from qa_core.orchestration.continuous import render_continuous, run_continuous
from qa_core.schemas import ExecutionReport, ExecutionResult, StepStatus
from tests.test_governance import record

ROOT = Path(__file__).resolve().parents[1]


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=owner@acme.test", "-c", "user.name=o", *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def product(tmp_path):
    root = tmp_path / "fx"
    shutil.copytree(ROOT / "examples" / "ref-app-py", root, ignore=shutil.ignore_patterns("__pycache__", "node_modules", ".pytest_cache", ".venv", "uv.lock"))
    git(root, "init", "-q", "-b", "main"); git(root, "add", "-A"); git(root, "commit", "-q", "-m", "A")
    (root / "README.md").write_text("b\n"); git(root, "commit", "-qam", "B")
    ws = tmp_path / "ws"; ws.mkdir()
    shutil.copy(ROOT / "examples" / "cohorts" / "cohorts.example.yaml", ws / "cohorts.yaml")
    svc = IntelligenceService(ws)
    svc.onboard(root, product_id="fx")
    return svc, root


FLAKY = "test:tests/test_orders.py::test_create_and_list_orders"
STEADY = "test:tests/test_auth.py::test_login_ok"


def test_flaky_tests_get_quarantine_proposals_with_owner(product):
    svc, root = product
    head = git(root, "rev-parse", "HEAD")
    record(svc, head, [(FLAKY, "PASS", ["regression"], [FLAKY]), (STEADY, "PASS", ["regression"], [STEADY])])
    record(svc, head, [(FLAKY, "FAIL", ["regression"], [FLAKY]), (STEADY, "PASS", ["regression"], [STEADY])])
    rep = run_continuous(svc, "fx")
    assert [f["test_id"] for f in rep.flaky] == [FLAKY]
    prop = rep.flaky[0]["proposal"]
    assert prop["decision"] == "QUARANTINE" and prop["owner"] == "owner@acme.test" and prop["expires_in_days"] == 14
    assert rep.snapshot["fresh"] and "calibration skipped" in rep.notes[0]
    assert FLAKY in render_continuous(rep)


def test_selection_misses_raise_the_sample_rate(product, monkeypatch):
    svc, _root = product

    def fake_run_automation(svc_, pkg, opts, gateway=None, progress=None):
        assert opts.full_suite
        sel = {t if t.startswith("test:") else f"test:{t}" for t in pkg.regression.selected}
        outside = next(t.id for t in svc_.store.nodes(svc_.latest("fx").id) if t.id.startswith("test:") and t.id not in sel)
        return ExecutionReport(product_id="fx", package_run_id=pkg.run_id, environment_id="test-01", profile="quick", mode="skeleton",
                               results=[ExecutionResult(job_id="j", test_id=outside, status=StepStatus.FAIL)])

    monkeypatch.setattr(aw, "run_automation", fake_run_automation)
    monkeypatch.setattr(aw, "write_report", lambda rep, d: (d, d))
    rep = run_continuous(svc, "fx", full_suite=True)
    assert rep.calibration["false_negative_rate"] == 1.0 and len(rep.calibration["missed_by_selection"]) == 1
    assert svc.product_config("fx")["regression"]["sample_rate"] == 0.1 and "5% -> 10%" in rep.tuning[0]
    pkg = run_change_workflow(svc, "fx", "HEAD~1", "HEAD", profile="quick", gateway=None)
    assert pkg.regression.sample_rate == 0.1, "the change workflow reads the tuned rate"
