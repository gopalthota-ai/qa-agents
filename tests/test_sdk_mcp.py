"""Python SDK against the real API app (in-process transport) and the MCP server's tool surface."""
from __future__ import annotations

import asyncio
import importlib
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from qa_agents_client import QAClient, QAError

ROOT = Path(__file__).resolve().parents[1]


def _repo(tmp: Path) -> Path:
    repo = tmp / "shop"
    shutil.copytree(ROOT / "examples" / "ref-app-py", repo, ignore=shutil.ignore_patterns("__pycache__", ".venv", ".pytest_cache", "uv.lock"))
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.email=t@qa", "-c", "user.name=t", "commit", "-q", "-m", "a"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    (repo / "README.md").write_text("docs\n")
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@qa", "-c", "user.name=t", "commit", "-qam", "b"], check=True, capture_output=True)
    return repo


def test_sdk_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_API_ROOT", str(tmp_path / "server"))
    monkeypatch.setenv("QA_API_ALLOW_LOCAL_PATHS", "1")
    import apps.api.main as m

    m = importlib.reload(m)
    token = m.tokens.create("acme", "dana", "admin")
    qa = QAClient("http://testserver", token, client=TestClient(m.app))
    assert qa.whoami()["workspace"] == "acme"
    qa.onboard("shop", path=str(_repo(tmp_path)))
    res = qa.analyze_change("shop", base="HEAD~1", head="HEAD", title="docs")
    assert "Quality package" in qa.package("shop", res["package"], markdown=True)
    rel = qa.assess_release("shop", since="HEAD~1")
    assert rel["decision"] == "HOLD" and qa.replay_release("shop", rel["id"])["reproduced"]
    with pytest.raises(QAError) as e:
        qa.grant_waiver("smoke", "sam", "smoke environment is down today", "dana", "2h")
    assert e.value.status == 422
    with pytest.raises(QAError):
        QAClient("http://testserver", "qa_bad", client=TestClient(m.app)).products()


def test_mcp_tools(tmp_path, monkeypatch):
    from intelligence.service import IntelligenceService

    monkeypatch.setenv("QA_WORKSPACE", str(tmp_path / "ws"))
    svc = IntelligenceService(tmp_path / "ws")
    shutil.copy(ROOT / "examples" / "cohorts" / "cohorts.example.yaml", svc.workspace / "cohorts.yaml")
    svc.onboard(_repo(tmp_path), product_id="shop")
    from apps.mcp import server

    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"list_products", "analyze_change", "assess_release", "list_defects", "capability"} <= names
    assert server.list_products()[0]["id"] == "shop"
    out = server.analyze_change("shop", "HEAD~1", "HEAD", "docs")
    assert out["package"] and Path(out["report"]).exists()
    assert server.assess_release("shop", since="HEAD~1")["decision"] == "HOLD"
    assert server.capability("tenant_isolation")["id"] == "tenant_isolation"
