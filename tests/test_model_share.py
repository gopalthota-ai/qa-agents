"""Sharing local models behind API keys (`qa models share`)."""
import json

import httpx
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from qa_core.model_gateway.share import KeyStore, ShareConfig, create_app, host_is_private


def upstream(calls):
    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path, json.loads(req.content) if req.content else None))
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}, {"name": "secret-model:latest"}]})
        if req.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.9"})
        return httpx.Response(200, json={"message": {"content": "{}"}, "done": True})
    return httpx.MockTransport(handler)


@pytest.fixture
def setup(tmp_path):
    keys = KeyStore(tmp_path / "keys.json")
    key = keys.create("hosted")
    calls = []
    app = create_app(ShareConfig(models=["qwen3:8b", "qwen3-embedding"]), keys, transport=upstream(calls))
    return TestClient(app), key, calls, keys, tmp_path


def test_keys_are_stored_hashed_and_can_be_revoked(setup):
    _, key, _, keys, tmp = setup
    assert key not in (tmp / "keys.json").read_text()
    assert keys.check(key) == "hosted" and keys.check(key + "x") is None
    assert keys.revoke("hosted") == 1 and keys.check(key) is None


def test_requests_without_a_valid_key_are_refused(setup):
    client, _, calls, _, _ = setup
    assert client.post("/api/chat", json={"model": "qwen3:8b"}).status_code == 401
    assert client.post("/api/chat", json={"model": "qwen3:8b"}, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert calls == []


def test_only_model_use_is_forwarded_never_admin_endpoints(setup):
    client, key, calls, _, _ = setup
    h = {"Authorization": f"Bearer {key}"}
    for path in ("/api/pull", "/api/delete", "/api/create", "/api/push", "/api/copy", "/api/generate"):
        assert client.post(path, json={"model": "qwen3:8b"}, headers=h).status_code == 403
    assert client.delete("/api/delete", headers=h).status_code == 403
    assert calls == []


def test_only_shared_models_are_used_or_listed(setup):
    client, key, calls, _, _ = setup
    h = {"Authorization": f"Bearer {key}"}
    assert client.post("/api/chat", json={"model": "secret-model"}, headers=h).status_code == 403
    r = client.post("/api/chat", json={"model": "qwen3:8b", "stream": True, "messages": []}, headers=h)
    assert r.status_code == 200 and calls[-1][1] == "/api/chat" and calls[-1][2]["stream"] is False
    assert client.post("/api/embed", json={"model": "qwen3-embedding", "input": ["x"]}, headers=h).status_code == 200
    names = [m["name"] for m in client.get("/api/tags", headers=h).json()["models"]]
    assert names == ["qwen3:8b"]
    assert client.get("/api/version", headers=h).status_code == 200


def test_public_addresses_need_an_explicit_choice():
    assert host_is_private("127.0.0.1") and host_is_private("100.101.102.103") and host_is_private("192.168.1.5")
    assert not host_is_private("0.0.0.0") and not host_is_private("8.8.8.8") and not host_is_private("llm.example.com")


def test_ollama_provider_sends_the_shared_key(monkeypatch):
    from qa_core.model_gateway.providers.ollama import OllamaProvider
    monkeypatch.setenv("QA_SHARED_API_KEY", "qsk_test")
    assert OllamaProvider("shared", "http://x:11500", api_key_env="QA_SHARED_API_KEY")._client.headers["authorization"] == "Bearer qsk_test"
    assert "authorization" not in OllamaProvider("local", "http://localhost:11434")._client.headers


def test_a_role_moved_to_the_shared_provider_keeps_its_settings(monkeypatch):
    from qa_core.model_gateway import Role, load_config
    monkeypatch.setenv("QA_MODEL_CLASSIFIER", "shared/qwen3:8b")
    r = load_config().route(Role.CLASSIFIER)
    assert (r.provider, r.model, r.think) == ("shared", "qwen3:8b", False) and r.num_ctx
    assert load_config().providers["shared"].type == "ollama"
