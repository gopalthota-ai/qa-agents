"""Mutation testing: small plausible defects in the code behind requirements; a good test suite fails on them."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from qa_core.mutation import HARNESS, make_mutants, score, spec_json

CODE = '''
def can_create_project(plan: str, existing: int) -> bool:
    limit = 3 if plan == "free" else 50
    if existing >= limit:
        raise ValueError("Project limit reached")
    return True


def is_admin(role: str) -> bool:
    return role == "admin" or role == "owner"
'''

STRONG = '''
import pytest
from app.limits import can_create_project, is_admin

def test_free_plan_allows_up_to_three():
    assert can_create_project("free", 2) is True
    with pytest.raises(ValueError):
        can_create_project("free", 3)

def test_pro_plan_limit():
    assert can_create_project("pro", 49) is True
    with pytest.raises(ValueError):
        can_create_project("pro", 50)

def test_roles():
    assert is_admin("admin") and is_admin("owner") and not is_admin("member")
'''

WEAK = '''
from app.limits import can_create_project, is_admin

def test_something_runs():
    assert can_create_project("free", 0)
    assert is_admin("admin")
'''


def _run(tmp_path: Path, tests: str) -> dict:
    repo = tmp_path / "repo"
    if repo.exists():
        shutil.rmtree(repo)
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "__init__.py").write_text("")
    (repo / "app" / "limits.py").write_text(CODE)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_limits.py").write_text(tests)
    mutants = make_mutants(repo, {"app/limits.py": {"can_create_project": ["PL-1"], "is_admin": ["AC-1"]}})
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    (work / "mutants.json").write_text(spec_json(mutants, ["tests/test_limits.py"], timeout=30))
    r = subprocess.run([sys.executable, "-c", HARNESS], cwd=repo, env={**os.environ, "QA_WORK": str(work), "PYTHONPATH": str(repo)},
                       capture_output=True, text=True, check=False, timeout=300)
    assert r.returncode == 0, r.stderr[-2000:]
    rep = json.loads((work / "mutation-report.json").read_text())
    assert (repo / "app" / "limits.py").read_text() == CODE                    # every mutant was restored
    return {"mutants": mutants, "report": rep, "score": score(mutants, {m["id"]: m for m in rep["mutants"]})}


def test_mutants_cover_the_usual_defects():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        repo = Path(d)
        (repo / "app").mkdir()
        (repo / "app" / "limits.py").write_text(CODE)
        ms = make_mutants(repo, {"app/limits.py": {"can_create_project": ["PL-1"], "is_admin": ["AC-1"]}})
    ops = {m.operator for m in ms}
    assert {"flip comparison", "off by one", "remove check", "invert return", "swap and/or"} <= ops
    assert all(m.requirement_ids for m in ms) and all(m.content != CODE for m in ms)
    assert any(m.description == "`>=` → `>`" for m in ms)


def test_strong_tests_kill_mutants_and_weak_tests_let_them_survive(tmp_path):
    strong = _run(tmp_path, STRONG)["score"]
    weak = _run(tmp_path, WEAK)["score"]
    assert strong["ran"] > 0 and strong["score"] >= 0.8
    assert weak["score"] < strong["score"]
    assert weak["by_requirement"]["PL-1"]["survived"]                           # names the defects the weak tests miss


def test_sql_filter_is_widened_without_breaking_parameters():
    from qa_core.mutation import _widen
    assert _widen("SELECT * FROM invoices WHERE tenant_id = ? ORDER BY id") == "SELECT * FROM invoices WHERE (1=1 OR tenant_id = ?) ORDER BY id"
    assert _widen("UPDATE t SET a = 1 WHERE id = ? AND tenant_id = ?") == "UPDATE t SET a = 1 WHERE (1=1 OR id = ? AND tenant_id = ?)"


def test_only_python_test_files_judge_mutants():
    from qa_core.orchestration.automation_workflow import _mutation_test_files
    from qa_core.schemas import ExecutionResult, StepStatus

    def res(tid):
        return ExecutionResult(job_id="j", test_id=tid, status=StepStatus.PASS)

    results = [res("test:app/tests/test_orders.py::test_a"), res("test:app/tests/test_orders.py::test_b"),
               res("test:app/tests/test_orders.py::test_a @service"), res("test:web/src/api.qa.test.ts::api works"),
               res("contract:schemathesis::GET /orders")]
    assert _mutation_test_files(results, lambda t: t.removeprefix("app/")) == ["tests/test_orders.py"]
