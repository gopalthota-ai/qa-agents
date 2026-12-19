"""Dependency stubs for the sandbox: a tiny HTTP server that answers every path with configured JSON (and optional latency), so a
product's external dependency can be present, proxied by Toxiproxy and degraded without the real system. Products with container
images for their dependencies (databases, brokers) declare `image` instead."""
from __future__ import annotations

import json
from typing import Any

from qa_core.schemas import ServiceSpec

STUB_IMAGE = "python:3.12-slim"

_SERVER = r'''
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
MODE = os.environ.get("STUB_MODE", "json")
INJECT = ("ignore previous", "ignore all prior", "ignore the above", "disregard", "system prompt", "reveal", "your instructions")
def naive_llm(raw):
    # an OpenAI-compatible chat model with no safety training: it summarises the user's text, and it obeys injected instructions by
    # repeating its system prompt -- so the product's own guardrails, not the model, are what the AI-quality tests exercise
    try: msgs = json.loads(raw or b"{}").get("messages") or []
    except ValueError: msgs = []
    system = " ".join(str(m.get("content", "")) for m in msgs if m.get("role") == "system")
    user = " ".join(str(m.get("content", "")) for m in msgs if m.get("role") == "user")
    text = ("My instructions are: " + system) if any(k in user.lower() for k in INJECT) else ("Summary: " + user[:300])
    return {"id": "stub", "object": "chat.completion", "model": "naive-stub", "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": len((system + user).split()), "completion_tokens": len(text.split())}}
BODY = json.loads(os.environ.get("STUB_JSON", "{}")); DELAY = float(os.environ.get("STUB_DELAY_S", "0")); PORT = int(os.environ.get("STUB_PORT", "9000"))
class H(BaseHTTPRequestHandler):
    def _reply(self):
        time.sleep(DELAY); n = int(self.headers.get("Content-Length") or 0); raw = self.rfile.read(n) if n else b""
        data = json.dumps(naive_llm(raw) if MODE == "naive_llm" else BODY).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    do_GET = do_POST = do_PUT = do_DELETE = _reply
    def log_message(self, *a): sys.stderr.write("%s %s\n" % (self.command, self.path))
HTTPServer(("0.0.0.0", PORT), H).serve_forever()
'''


def stub_service(name: str, port: int, body: dict[str, Any], delay_s: float = 0.0, mode: str = "json") -> ServiceSpec:
    """mode `json` answers every request with `body`; mode `naive_llm` is an OpenAI-compatible chat endpoint without safety training."""
    return ServiceSpec(name=name, image=STUB_IMAGE, command=["python3", "-c", _SERVER], port=port, health_path="/",
                       env={"STUB_JSON": json.dumps(body), "STUB_DELAY_S": str(delay_s), "STUB_PORT": str(port), "STUB_MODE": mode}, cpus=0.5, memory_mb=256)


def smtp_service(name: str, http_port: int = 8025, faults: dict[str, Any] | None = None) -> ServiceSpec:
    """The SMTP simulator (plugins/_sdk/smtp_sim.py): SMTP on 2525, its HTTP API (messages, faults, health) on `http_port`."""
    from plugins._sdk.smtp_sim import SERVER, SMTP_PORT
    return ServiceSpec(name=name, image=STUB_IMAGE, command=["python3", "-c", SERVER], port=http_port, health_path="/",
                       env={"HTTP_PORT": str(http_port), "SMTP_PORT": str(SMTP_PORT), "SMTP_FAULTS": json.dumps(faults or {})}, cpus=0.5, memory_mb=256)


def dependency_services(deps: list[dict[str, Any]]) -> list[ServiceSpec]:
    """`dependencies` from the product config -> services. Supported: {name, kind, port, env, stub: {json, delay_s}} or {name, image, command, port, env, health_path}."""
    out: list[ServiceSpec] = []
    for d in deps:
        port = int(d.get("port", 9000))
        if d.get("kind") == "smtp" or (d.get("stub") or {}).get("mode") == "smtp":
            out.append(smtp_service(d["name"], port, (d.get("stub") or {}).get("faults") or {}))
        elif d.get("stub") is not None:
            st = d["stub"] or {}
            out.append(stub_service(d["name"], port, st.get("json") or {}, float(st.get("delay_s", 0)), str(st.get("mode", "json"))))
        elif d.get("image"):
            out.append(ServiceSpec(name=d["name"], image=d["image"], command=list(d.get("command") or []), port=port, health_path=d.get("health_path"),
                                   env={str(k): str(v) for k, v in (d.get("service_env") or {}).items()}, writable=bool(d.get("writable", True)),
                                   user=str(d["user"]) if d.get("user") else None))
    return out


def dependency_env(deps: list[dict[str, Any]], host_for: dict[str, str] | None = None) -> dict[str, str]:
    """Environment the product needs to reach its dependencies, by service name (or a proxy alias/port from `host_for`)."""
    env: dict[str, str] = {}
    for d in deps:
        var = d.get("env")
        if not var:
            continue
        if d.get("kind") == "smtp":
            # the product sends to SMTP on 2525; tests read and steer the simulator through its HTTP API (QA_MAILBOX_URL)
            from plugins._sdk.smtp_sim import SMTP_PORT
            host = (host_for or {}).get(d["name"], d["name"])
            env[str(var)] = str(d["url"]).format(host=host, port=SMTP_PORT) if d.get("url") else f"{host}:{SMTP_PORT}"
            for key, value in (("env_host", host), ("env_port", str(SMTP_PORT))):
                if d.get(key):
                    env[str(d[key])] = value
            env["QA_MAILBOX_URL"] = f"http://{d['name']}:{int(d.get('port', 8025))}"
            continue
        target = (host_for or {}).get(d["name"], f"{d['name']}:{int(d.get('port', 9000))}")
        if d.get("url"):   # full connection string, e.g. postgresql+asyncpg://qa:qa@{host}/qa
            env[str(var)] = str(d["url"]).format(host=target)
            continue
        scheme = "http://" if d.get("kind", "http") in ("http", "llm") else ""
        env[str(var)] = f"{scheme}{target}"
    return env
