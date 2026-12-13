"""Defect lifecycle end to end in the sandbox: the seeded cross-tenant export leak (s006) is found by generated tests and drafted into the
ledger; after triage, a commit that does not fix it is REOPENED, and the real fix is VERIFIED by re-running the failing checks on the fixing
commit plus its regression selection. Skipped without a Docker daemon."""
from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from execution.defect_store import DefectStore
from intelligence.service import IntelligenceService
from plugins._sdk.images import docker_available
from qa_core.orchestration import AutomationOptions, run_automation
from qa_core.orchestration.change_workflow import run_change_workflow
from qa_core.orchestration.fix_verification import verify_fix

pytestmark = pytest.mark.skipif(not docker_available(), reason="docker daemon not available")
ROOT = Path(__file__).resolve().parents[1]
LEAK_FROM = 'FROM invoices WHERE tenant_id = ?", (tenant_id,))'
LEAK_TO = 'FROM invoices", ())'


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=t@qa", "-c", "user.name=t", *args], check=True, capture_output=True, text=True).stdout.strip()


def test_defect_found_triaged_reopened_then_verified():
    base = ROOT / "tests" / ".tmp-docker-ws" / uuid.uuid4().hex
    root = base / "fx"
    shutil.copytree(ROOT / "examples" / "ref-app-py", root, ignore=shutil.ignore_patterns("__pycache__", "node_modules", ".pytest_cache", ".venv", "uv.lock"))
    try:
        git(root, "init", "-q", "-b", "main"); git(root, "add", "-A"); git(root, "commit", "-q", "-m", "base")
        ws = base / "ws"; ws.mkdir()
        shutil.copy(ROOT / "examples" / "cohorts" / "cohorts.example.yaml", ws / "cohorts.yaml")
        svc = IntelligenceService(ws)
        svc.onboard(root, product_id="fx")
        exp = root / "app" / "export.py"
        exp.write_text(exp.read_text().replace(LEAK_FROM, LEAK_TO)); git(root, "commit", "-qam", "export: simplify query")
        pkg = run_change_workflow(svc, "fx", "HEAD~1", "HEAD", profile="quick", gateway=None, title="export change")
        rep = run_automation(svc, pkg, AutomationOptions(plugins=["pytest"], include_regression=True, repair=False, environment_id="test-01"), gateway=None, progress=print)
        store = DefectStore(ws)
        drafts = store.list("fx", {"draft"})
        assert drafts, [(r.test_id, r.status.value, r.message[:120]) for r in rep.results if r.status.value != "PASS"]
        d = next(x for x in drafts if any("export" in t or "tenant" in t for t in x.test_ids + x.capability_ids))
        assert d.repro["plugin"] == "pytest" and d.repro["files"] and d.head_sha == git(root, "rev-parse", "HEAD")
        store.transition(d.id, "approved", by="lee", note="confirmed cross-tenant leak")
        # a commit that does not fix it
        (root / "README.md").write_text("notes\n"); git(root, "commit", "-qam", "docs")
        fv = verify_fix(svc, d.id, "HEAD", by="lee", progress=print)
        assert fv.outcome == "REOPENED", (fv.notes, fv.reproduction)
        assert store.get(d.id).status == "reopened"
        # the real fix
        exp.write_text(exp.read_text().replace(LEAK_TO, LEAK_FROM)); git(root, "commit", "-qam", "fix: restore tenant filter on export")
        fv = verify_fix(svc, d.id, "HEAD", by="lee", progress=print)
        assert fv.outcome == "VERIFIED", (fv.notes, fv.reproduction, fv.regression)
        assert all(x["status"] == "PASS" and x["verdict"] == "VERIFIED" for x in fv.reproduction) and fv.regression["executed"] > 0
        got = store.get(d.id)
        assert got.status == "verified" and [h["to"] for h in got.history][-4:] == ["fix_proposed", "reopened", "fix_proposed", "verified"]
        assert set(svc.products()) == {"fx"}, "temporary fix products are unregistered"
        assert (ws / "products" / "fx" / "fixes" / d.id).exists(), "fix evidence is stored for the release workflow"
    finally:
        shutil.rmtree(base, ignore_errors=True)
