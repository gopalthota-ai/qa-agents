"""Share local Ollama models with a hosted qa-agents server, behind API keys.

Ollama has no authentication, so it stays on localhost. This gateway listens in front of it, accepts only requests
that carry a valid key, forwards only what the model gateway needs (chat, embeddings, model listing and details)
for the models allowed here, and never the admin endpoints (pull, push, create, copy, delete). Keys are stored
hashed. Logs record who called which model and how long it took, never prompt content.

Run on a private network (Tailscale) or behind a tunnel with TLS; plain HTTP to a public address is refused unless
explicitly allowed.
"""
import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("qa.share")

FORWARD_POST = {"/api/chat", "/api/embed", "/api/show"}
FORWARD_GET = {"/api/version", "/api/tags"}
MAX_BODY = 4 * 1024 * 1024          # prompts are capped well below this by the agents
DEFAULT_KEYS = Path.home() / ".qa" / "share-keys.json"


# -- keys -------------------------------------------------------------------------------------------------------
class KeyStore:
    """API keys for the shared gateway, stored as SHA-256 hashes (a key is shown once, when created)."""

    def __init__(self, path: Path = DEFAULT_KEYS):
        self.path = path

    def _load(self) -> dict[str, dict[str, Any]]:
        return json.loads(self.path.read_text()) if self.path.exists() else {}

    def _save(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=1))
        self.path.chmod(0o600)

    def create(self, name: str) -> str:
        key = "qsk_" + secrets.token_urlsafe(32)
        data = self._load()
        data[hashlib.sha256(key.encode()).hexdigest()] = {"name": name, "created_at": datetime.now(UTC).isoformat()}
        self._save(data)
        return key

    def revoke(self, name: str) -> int:
        data = self._load()
        keep = {h: v for h, v in data.items() if v.get("name") != name}
        self._save(keep)
        return len(data) - len(keep)

    def names(self) -> list[str]:
        return sorted(v["name"] for v in self._load().values())

    def check(self, key: str) -> str | None:
        """The key's name when it is valid; compares hashes in constant time."""
        h = hashlib.sha256(key.encode()).hexdigest()
        for stored, rec in self._load().items():
            if hmac.compare_digest(stored, h):
                return rec.get("name", "?")
        return None


# -- gateway ----------------------------------------------------------------------------------------------------
@dataclass
class ShareConfig:
    upstream: str = "http://127.0.0.1:11434"
    models: list[str] = field(default_factory=list)      # allowed models; empty means every model the upstream has
    concurrency: int = 2                                   # requests sent to the model at once
    queue: int = 8                                         # requests waiting beyond that; more are refused with 429
    timeout_s: float = 900.0


def _model_allowed(model: str | None, allowed: list[str]) -> bool:
    if not allowed:
        return True
    if not model:
        return False
    norm = (lambda m: m if ":" in m else m + ":latest")
    return norm(model) in {norm(a) for a in allowed}


def create_app(cfg: ShareConfig, keys: KeyStore, transport: httpx.AsyncBaseTransport | None = None):
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse, Response

    app = FastAPI(title="qa-agents shared models", docs_url=None, redoc_url=None, openapi_url=None)
    sem = asyncio.Semaphore(cfg.concurrency)
    state = {"waiting": 0}
    client = httpx.AsyncClient(base_url=cfg.upstream, timeout=cfg.timeout_s, transport=transport)

    def deny(code: int, msg: str) -> JSONResponse:
        return JSONResponse({"error": msg}, status_code=code)

    @app.get("/healthz")
    async def healthz() -> dict:   # no key needed: says only that the gateway is up
        return {"ok": True}

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
    async def forward(path: str, request: Request):
        route = "/" + path
        auth = request.headers.get("authorization", "")
        who = keys.check(auth[7:]) if auth.lower().startswith("bearer ") else None
        if who is None:
            return deny(401, "missing or invalid API key")
        allowed = (request.method == "GET" and route in FORWARD_GET) or (request.method == "POST" and route in FORWARD_POST)
        if not allowed:
            return deny(403, f"{request.method} {route} is not shared")
        body: dict[str, Any] = {}
        if request.method == "POST":
            raw = await request.body()
            if len(raw) > MAX_BODY:
                return deny(413, "request too large")
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return deny(400, "body must be JSON")
            if not _model_allowed(body.get("model") or body.get("name"), cfg.models):
                return deny(403, f"model {body.get('model') or body.get('name')!r} is not shared")
            if route == "/api/chat":
                body["stream"] = False
        if route == "/api/tags":
            r = await client.get(route)
            data = r.json()
            data["models"] = [m for m in data.get("models", []) if _model_allowed(m.get("name"), cfg.models)]
            return JSONResponse(data, status_code=r.status_code)
        if route == "/api/version":
            r = await client.get(route)
            return Response(r.content, status_code=r.status_code, media_type="application/json")
        if state["waiting"] >= cfg.queue + cfg.concurrency:
            return deny(429, "busy: too many requests waiting, retry later")
        state["waiting"] += 1
        t0 = time.perf_counter()
        try:
            async with sem:
                r = await client.post(route, json=body)
        except httpx.HTTPError as e:
            return deny(502, f"model server unavailable: {type(e).__name__}")
        finally:
            state["waiting"] -= 1
        log.info("%s %s model=%s status=%s %dms", who, route, body.get("model"), r.status_code, int((time.perf_counter() - t0) * 1000))
        return Response(r.content, status_code=r.status_code, media_type="application/json")

    @app.on_event("shutdown")
    async def _close() -> None:
        await client.aclose()

    return app


def host_is_private(host: str) -> bool:
    """Loopback, private ranges and Tailscale's 100.64.0.0/10 count as private; anything else is public."""
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.is_unspecified:                      # 0.0.0.0 / :: listen on every network, public ones included
        return False
    return ip.is_loopback or ip.is_private or ip in ipaddress.ip_network("100.64.0.0/10")
