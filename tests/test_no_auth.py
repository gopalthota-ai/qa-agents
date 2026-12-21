"""Local no-auth mode (`qa serve --no-auth`): requests from this machine without a token act as admin of the configured workspace;
remote clients, portal mode and the default configuration still require a token."""
from __future__ import annotations

import importlib

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner


def load(tmp_path, monkeypatch, **env):
    monkeypatch.setenv("QA_API_ROOT", str(tmp_path / "server"))
    for k in ("QA_API_NO_AUTH", "QA_API_NO_AUTH_WORKSPACE", "QA_PORTAL"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    import apps.api.main as m

    return importlib.reload(m)


def local(m):
    return TestClient(m.app, client=("127.0.0.1", 50000))


def test_default_requires_token(tmp_path, monkeypatch):
    m = load(tmp_path, monkeypatch)
    assert local(m).get("/api/v1/whoami").status_code == 401
    assert local(m).get("/api/v1/health").json()["auth"] == "token"


def test_no_auth_local_request_is_admin(tmp_path, monkeypatch):
    m = load(tmp_path, monkeypatch, QA_API_NO_AUTH="1", QA_API_NO_AUTH_WORKSPACE="acme")
    c = local(m)
    assert c.get("/api/v1/whoami").json() == {"workspace": "acme", "name": "local", "role": "admin"}
    assert c.get("/api/v1/whoami", headers={"Authorization": "Bearer "}).status_code == 200  # the UI's empty token
    assert c.get("/api/v1/products").status_code == 200
    assert c.get("/api/v1/health").json()["auth"] == "none"


def test_no_auth_still_resolves_and_checks_a_sent_token(tmp_path, monkeypatch):
    m = load(tmp_path, monkeypatch, QA_API_NO_AUTH="1")
    t = m.tokens.create("globex", "lee", "viewer")
    c = local(m)
    assert c.get("/api/v1/whoami", headers={"Authorization": f"Bearer {t}"}).json()["name"] == "lee"
    assert c.get("/api/v1/whoami", headers={"Authorization": "Bearer qa_wrong"}).status_code == 401


def test_no_auth_refuses_remote_clients(tmp_path, monkeypatch):
    m = load(tmp_path, monkeypatch, QA_API_NO_AUTH="1")
    assert TestClient(m.app, client=("203.0.113.7", 50000)).get("/api/v1/whoami").status_code == 401


def test_no_auth_is_off_with_portal(tmp_path, monkeypatch):
    m = load(tmp_path, monkeypatch, QA_API_NO_AUTH="1", QA_PORTAL="1")
    assert local(m).get("/api/v1/whoami").status_code == 401


@pytest.mark.parametrize("args", [["--host", "0.0.0.0"], ["--portal"]])
def test_serve_refuses_unsafe_no_auth(tmp_path, monkeypatch, args):
    from apps.cli.main import app

    monkeypatch.setattr("uvicorn.run", lambda *a, **k: pytest.fail("server must not start"))
    r = CliRunner().invoke(app, ["serve", "--no-auth", "--root", str(tmp_path / "srv"), *args])
    assert r.exit_code == 2
