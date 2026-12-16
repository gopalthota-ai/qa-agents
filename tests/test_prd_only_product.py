"""A product can start from its requirements alone: PRD analyses work before there is code; code-dependent work waits for the repository."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from intelligence.service import IntelligenceService, ProductRegistryError
from qa_core.orchestration import run_change_workflow, run_feature_workflow

PRD = """# Invoice export
R1. Only users with the billing admin role may export invoices. Other roles must receive 403.
R2. An export must only contain invoices belonging to the requesting user's tenant.
"""


def test_requirements_only_product_then_attach_the_code(tmp_path):
    svc = IntelligenceService(tmp_path / "ws")
    svc.create_requirements_product("shop")
    assert svc.is_requirements_only("shop")
    with pytest.raises(ProductRegistryError, match="already exists"):
        svc.create_requirements_product("shop")
    svc.set_product_config("shop", "slos", {"default": {"p95_ms": 500}})

    doc = tmp_path / "prd.md"
    doc.write_text(PRD)
    pkg = run_feature_workflow(svc, "shop", doc, profile="quick", gateway=None, title="Invoice export")
    assert [r.id for r in pkg.requirements] == ["R1", "R2"] and all(not r.mapped_nodes for r in pkg.requirements)
    st = pkg.prd_strategy
    assert st is not None and "No code yet" in st.summary and any("no code yet" in x for x in st.scope_in)
    assert any("Access control" == a.kind for a in st.approach) and all("(" not in a.how for a in st.approach)   # no tools guessed
    assert pkg.test_cases

    with pytest.raises(ProductRegistryError, match="attach its repository"):
        run_change_workflow(svc, "shop", "HEAD~1", "HEAD", profile="quick")

    repo = tmp_path / "repo"
    shutil.copytree(Path(__file__).resolve().parents[1] / "examples" / "ref-app-py", repo, ignore=shutil.ignore_patterns(".venv", "node_modules", "__pycache__"))
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True)
    snap, prof = svc.attach_repo("shop", repo)
    assert not svc.is_requirements_only("shop") and snap.stats.get("files") and prof.endpoints
    assert svc.product_config("shop")["slos"]["default"]["p95_ms"] == 500        # configuration survives attaching the code
    again = run_feature_workflow(svc, "shop", doc, profile="quick", gateway=None, title="Invoice export")
    assert any(r.mapped_nodes for r in again.requirements) and "No code yet" not in again.prd_strategy.summary
