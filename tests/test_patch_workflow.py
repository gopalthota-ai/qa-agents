"""Patch-driven workflow on a three-branch fixture: the fix cherry-picks cleanly onto one release branch and conflicts on the other
(the same line diverged there). Without Docker the per-version package and regression selection are still produced; execution is NOT_RUN."""
from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from intelligence.service import IntelligenceService
from qa_core.orchestration import PatchOptions, render_patch_report, run_patch
from qa_core.schemas import StepStatus

ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / "examples" / "ref-app-py"
FIX_FROM = 'rows = get_db().query("SELECT * FROM orders WHERE tenant_id = ? ORDER BY created_at", (ctx.tenant_id,))'
FIX_TO = 'rows = get_db().query("SELECT * FROM orders WHERE tenant_id = ? ORDER BY created_at, id", (ctx.tenant_id,))'
DIVERGED = 'rows = get_db().query("SELECT * FROM orders WHERE tenant_id = ? ORDER BY created_at DESC LIMIT 500", (ctx.tenant_id,))'


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=t@qa", "-c", "user.name=t", *args], check=True, capture_output=True, text=True).stdout


def make_three_branch_fixture(base: Path, *, commit_fix: bool = True) -> tuple[Path, IntelligenceService]:
    root = base / "fx"
    shutil.copytree(REF, root, ignore=shutil.ignore_patterns("__pycache__", "node_modules", ".pytest_cache", ".venv"))
    git(root, "init", "-q", "-b", "main"); git(root, "add", "-A"); git(root, "commit", "-q", "-m", "base")
    orders = root / "app" / "orders.py"
    # release-1.0 diverged on the very line the fix touches -> conflict
    git(root, "checkout", "-q", "-b", "release-1.0")
    orders.write_text(orders.read_text().replace(FIX_FROM, DIVERGED)); git(root, "commit", "-qam", "1.0: cap order listing")
    # release-1.1 changed something unrelated -> clean cherry-pick
    git(root, "checkout", "-q", "main"); git(root, "checkout", "-q", "-b", "release-1.1")
    (root / "README.md").write_text((root / "README.md").read_text() + "\n\nrelease 1.1 notes\n"); git(root, "commit", "-qam", "1.1: notes")
    # the fix on main
    git(root, "checkout", "-q", "main")
    orders.write_text(orders.read_text().replace(FIX_FROM, FIX_TO))
    if commit_fix:
        git(root, "commit", "-qam", "fix: stable ordering of order listing")
    ws = base / "ws"; ws.mkdir()
    shutil.copy(ROOT / "examples" / "cohorts" / "cohorts.example.yaml", ws / "cohorts.yaml")
    svc = IntelligenceService(ws)
    svc.onboard(root, product_id="fx")
    return root, svc


@pytest.fixture
def three_branches():
    base = ROOT / "tests" / ".tmp-docker-ws" / uuid.uuid4().hex
    base.mkdir(parents=True)
    yield base
    shutil.rmtree(base, ignore_errors=True)


def test_patch_cherry_pick_conflict_is_a_result_and_clean_target_gets_its_own_plan(three_branches):
    root, svc = make_three_branch_fixture(three_branches)
    rep = run_patch(svc, "fx", PatchOptions(targets=["release-1.0", "release-1.1"], base_ref="main~1", head_ref="main", execute=False, title="stable ordering"))
    assert len(rep.commits) == 1
    by = {v.target: v for v in rep.versions}
    v10, v11 = by["release-1.0"], by["release-1.1"]
    assert not v10.applied and v10.conflicts == ["app/orders.py"] and v10.recommendation == "RESOLVE_CONFLICT"
    assert v11.applied and v11.method == "cherry-pick" and v11.applied_sha and v11.package_run_id
    assert v11.impacted > 0 and v11.regression_selected > 0, "the release branch's own impact and regression selection"
    assert v11.recommendation == "PLANNED" and v11.results["executed"] == 0
    results = {r.test_id: r for r in rep.results}
    assert results["patch:release-1.0::apply"].status == StepStatus.FAIL and "app/orders.py" in results["patch:release-1.0::apply"].message
    assert results["patch:release-1.1::apply"].status == StepStatus.PASS
    # worktrees and temporary products are gone; the release branches are untouched
    assert not (svc.workspace / "patches").exists() or not any((svc.workspace / "patches").iterdir())
    assert set(svc.products()) == {"fx"}
    assert "release 1.1 notes" in git(root, "show", "release-1.1:README.md")
    assert FIX_TO not in git(root, "show", "release-1.1:app/orders.py"), "the fix landed in a worktree commit, not on the branch itself"
    md = render_patch_report(rep)
    assert "RESOLVE_CONFLICT" in md and "PLANNED" in md


def test_patch_from_working_tree_uses_three_way_apply(three_branches):
    root, svc = make_three_branch_fixture(three_branches, commit_fix=False)
    rep = run_patch(svc, "fx", PatchOptions(targets=["release-1.1", "release-1.0"], base_ref="main", head_ref=None, execute=False))
    by = {v.target: v for v in rep.versions}
    assert by["release-1.1"].applied and by["release-1.1"].method == "apply"
    assert not by["release-1.0"].applied and by["release-1.0"].conflicts == ["app/orders.py"]
    assert git(root, "status", "--porcelain").strip() == "M app/orders.py", "the working tree of the product is left alone"
