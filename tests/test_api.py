"""REST API: token auth, workspace isolation, role limits, onboarding rules, background jobs for change analysis and release assessment,
waiver and defect rules enforced at the API as well as in the core."""
from __future__ import annotations

import importlib
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_API_ROOT", str(tmp_path / "server"))
    monkeypatch.setenv("QA_API_ALLOW_LOCAL_PATHS", "1")
    import apps.api.main as m

    m = importlib.reload(m)
    repo = tmp_path / "shop"
    shutil.copytree(ROOT / "examples" / "ref-app-py", repo, ignore=shutil.ignore_patterns("__pycache__", ".venv", ".pytest_cache", "uv.lock"))
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.email=t@qa", "-c", "user.name=t", "commit", "-q", "-m", "a"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    (repo / "README.md").write_text("docs\n")
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@qa", "-c", "user.name=t", "commit", "-qam", "b"], check=True, capture_output=True)
    toks = {"a": m.tokens.create("acme", "dana", "admin"), "b": m.tokens.create("globex", "lee", "member"), "v": m.tokens.create("acme", "vic", "viewer")}
    return TestClient(m.app), toks, repo


def h(t):
    return {"Authorization": f"Bearer {t}"}


def wait(c, t, job, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        j = c.get(f"/api/v1/jobs/{job['id']}", headers=h(t)).json()
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.3)
    raise AssertionError(f"job {job['id']} did not finish")


def test_auth_isolation_and_roles(api):
    c, t, repo = api
    assert c.get("/api/v1/products").status_code == 401
    assert c.get("/api/v1/products", headers=h("qa_nope")).status_code == 401
    assert c.get("/api/v1/whoami", headers=h(t["a"])).json() == {"workspace": "acme", "name": "dana", "role": "admin"}
    j = c.post("/api/v1/products", json={"product_id": "shop", "path": str(repo)}, headers=h(t["a"])).json()
    assert wait(c, t["a"], j)["status"] == "succeeded"
    assert [p["id"] for p in c.get("/api/v1/products", headers=h(t["a"])).json()] == ["shop"]
    # another workspace sees nothing of acme's
    assert c.get("/api/v1/products", headers=h(t["b"])).json() == []
    assert c.get("/api/v1/products/shop", headers=h(t["b"])).status_code == 404
    assert c.get(f"/api/v1/jobs/{j['id']}", headers=h(t["b"])).status_code == 404
    # viewers read but never write
    assert c.get("/api/v1/products", headers=h(t["v"])).status_code == 200
    assert c.post("/api/v1/products/shop/changes", json={}, headers=h(t["v"])).status_code == 403


def test_onboarding_rules(api, monkeypatch):
    c, t, _repo = api
    bad = [{"product_id": "x", "repo_url": "http://github.com/a/b"}, {"product_id": "x", "repo_url": "https://evil.example/a/b"},
           {"product_id": "x", "repo_url": "https://user:pw@github.com/a/b"}, {"product_id": "../x", "repo_url": "https://github.com/a/b"}]
    for body in bad:
        assert c.post("/api/v1/products", json=body, headers=h(t["a"])).status_code == 400, body
    monkeypatch.delenv("QA_API_ALLOW_LOCAL_PATHS")
    assert c.post("/api/v1/products", json={"product_id": "x", "path": "/etc"}, headers=h(t["a"])).status_code == 403


def test_change_release_waiver_and_defect_flow(api):
    c, t, repo = api
    wait(c, t["a"], c.post("/api/v1/products", json={"product_id": "shop", "path": str(repo)}, headers=h(t["a"])).json())
    j = wait(c, t["a"], c.post("/api/v1/products/shop/changes", json={"base": "HEAD~1", "head": "HEAD", "title": "docs"}, headers=h(t["a"])).json())
    assert j["status"] == "succeeded", j
    run_id = j["result"]["package"]
    assert [p["run_id"] for p in c.get("/api/v1/products/shop/packages", headers=h(t["a"])).json()] == [run_id]
    pkg = c.get(f"/api/v1/products/shop/packages/{run_id}", headers=h(t["a"])).json()
    assert pkg["applicability"]["decisions"] and "Quality package" in c.get(f"/api/v1/products/shop/packages/{run_id}/markdown", headers=h(t["a"])).text
    r = wait(c, t["a"], c.post("/api/v1/products/shop/releases", json={"since": "HEAD~1"}, headers=h(t["a"])).json())
    assert r["status"] == "succeeded" and r["result"]["decision"] == "HOLD", r
    rid = r["result"]["release"]
    rec = c.get(f"/api/v1/products/shop/releases/{rid}", headers=h(t["a"])).json()
    assert any(g["gate_id"] == "smoke" for g in rec["gates"])
    assert c.post(f"/api/v1/products/shop/releases/{rid}/replay", headers=h(t["a"])).json()["reproduced"] is True
    # waivers: non-waivable refused; a member cannot approve in someone else's name
    w = {"gate_id": "smoke", "owner": "sam", "reason": "smoke environment down for maintenance", "approved_by": "dana", "expires_in": "4h"}
    assert c.post("/api/v1/waivers", json=w, headers=h(t["a"])).status_code == 422
    w2 = {**w, "gate_id": "regression_mandatory", "approved_by": "someone-else"}
    assert c.post("/api/v1/waivers", json=w2, headers=h(t["b"])).status_code == 403
    ok = c.post("/api/v1/waivers", json={**w2, "approved_by": "dana"}, headers=h(t["a"]))
    assert ok.status_code == 201 and c.get("/api/v1/waivers", headers=h(t["a"])).json()[0]["gate_id"] == "regression_mandatory"
    assert c.get("/api/v1/waivers", headers=h(t["b"])).json() == [], "waivers are per workspace"
    assert c.post("/api/v1/defects/def_x/transition", json={"to": "verified"}, headers=h(t["a"])).status_code == 400
    assert c.get("/api/v1/benchmarks", headers=h(t["a"])).json()["dev-release"]["false_release_approvals"] == 0
    assert c.get("/api/v1/registry", headers=h(t["a"])).json()["capabilities"]


def test_execution_can_be_disabled_for_hosted_servers(api, monkeypatch):
    c, t, _repo = api
    monkeypatch.setenv("QA_API_EXECUTION", "disabled")
    r = c.post("/api/v1/products/shop/automation", json={"package": "x"}, headers=h(t["a"]))
    assert r.status_code == 403 and "execution is disabled" in r.json()["detail"]
    assert c.post("/api/v1/products/shop/patches", json={"targets": ["r"], "base": "a"}, headers=h(t["a"])).status_code == 403
    assert c.get("/api/v1/health").json()["execution"] == "disabled"
