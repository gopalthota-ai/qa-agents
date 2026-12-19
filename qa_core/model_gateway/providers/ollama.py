"""Ollama provider: native /api endpoints (also serves /v1 OpenAI-compatible, but native exposes capabilities)."""
from __future__ import annotations

import os
import time

import httpx

from ..base import CompletionRequest, CompletionResponse, GatewayError, ModelCapabilities


class OllamaProvider:
    def __init__(self, name: str, base_url: str = "http://localhost:11434", timeout: float = 600.0, api_key_env: str | None = None):
        self.name = name
        self.base_url = base_url.rstrip("/")
        # a shared Ollama behind `qa models share` needs a key; a local Ollama needs none
        key = os.environ.get(api_key_env, "") if api_key_env else ""
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout, headers=headers)

    def healthy(self) -> bool:
        try:
            return self._client.get("/api/version").status_code == 200
        except httpx.HTTPError:
            return False

    def list_models(self) -> list[str]:
        r = self._client.get("/api/tags")
        r.raise_for_status()
        return [m["name"] for m in r.json().get("models", [])]

    def capabilities(self, model: str) -> ModelCapabilities:
        r = self._client.post("/api/show", json={"model": model})
        if r.status_code != 200:
            raise GatewayError(f"ollama: model {model!r} not available ({r.status_code})")
        info = r.json()
        caps = set(info.get("capabilities", []))
        details = info.get("details", {})
        model_info = info.get("model_info", {})
        ctx = next((v for k, v in model_info.items() if k.endswith(".context_length")), None)
        return ModelCapabilities(
            provider=self.name,
            model=model,
            context_length=ctx,
            structured_output=True,  # Ollama supports `format` JSON schema for chat models
            tool_calling="tools" in caps,
            vision="vision" in caps,
            embedding="embedding" in caps,
            family=details.get("family"),
            parameter_size=details.get("parameter_size"),
            quantization=details.get("quantization_level"),
        )

    def complete(self, req: CompletionRequest) -> CompletionResponse:
        body: dict = {
            "model": req.model,
            "messages": [{"role": m.role, "content": m.content, **({"images": m.images} if m.images else {})} for m in req.messages],
            "stream": False,
            "options": {"temperature": req.temperature},
        }
        if req.num_ctx:
            body["options"]["num_ctx"] = req.num_ctx
        if req.max_tokens:
            body["options"]["num_predict"] = req.max_tokens
        if req.json_schema:
            body["format"] = req.json_schema
        if req.think is not None:
            body["think"] = req.think
        t0 = time.perf_counter()
        r = self._client.post("/api/chat", json=body)
        if r.status_code != 200:
            raise GatewayError(f"ollama chat failed {r.status_code}: {r.text[:300]}")
        data = r.json()
        return CompletionResponse(
            text=data.get("message", {}).get("content", ""),
            model=req.model,
            provider=self.name,
            prompt_tokens=data.get("prompt_eval_count"),
            completion_tokens=data.get("eval_count"),
            latency_ms=int((time.perf_counter() - t0) * 1000),
            raw={k: v for k, v in data.items() if k != "message"},
        )

    def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        r = self._client.post("/api/embed", json={"model": model, "input": texts})
        r.raise_for_status()
        return r.json()["embeddings"]
