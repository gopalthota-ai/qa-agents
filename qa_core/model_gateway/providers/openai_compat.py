"""OpenAI-compatible provider: vLLM, LM Studio, llama.cpp server, MLX server, hosted shared endpoint."""
from __future__ import annotations

import os
import time

import httpx

from ..base import CompletionRequest, CompletionResponse, GatewayError, ModelCapabilities


class OpenAICompatProvider:
    def __init__(self, name: str, base_url: str, api_key_env: str | None = None, timeout: float = 600.0,
                 structured_output: bool = True, context_length: int | None = None):
        self.name = name
        self.base_url = base_url.rstrip("/")
        key = os.environ.get(api_key_env, "") if api_key_env else ""
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout, headers=headers)
        self._structured = structured_output
        self._ctx = context_length

    def healthy(self) -> bool:
        try:
            return self._client.get("/models").status_code == 200
        except httpx.HTTPError:
            return False

    def list_models(self) -> list[str]:
        r = self._client.get("/models")
        r.raise_for_status()
        return [m["id"] for m in r.json().get("data", [])]

    def capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities(provider=self.name, model=model, context_length=self._ctx,
                                 structured_output=self._structured)

    def complete(self, req: CompletionRequest) -> CompletionResponse:
        body: dict = {
            "model": req.model,
            "messages": [{"role": m.role, "content": m.content if not m.images else
                          [{"type": "text", "text": m.content}, *[{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b}"}} for b in m.images]]}
                         for m in req.messages],
            "temperature": req.temperature,
        }
        if req.max_tokens:
            body["max_tokens"] = req.max_tokens
        if req.json_schema and self._structured:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "output", "schema": req.json_schema, "strict": True}}
        elif req.json_schema:
            body["response_format"] = {"type": "json_object"}
        t0 = time.perf_counter()
        r = self._client.post("/chat/completions", json=body)
        if r.status_code != 200:
            raise GatewayError(f"{self.name} chat failed {r.status_code}: {r.text[:300]}")
        data = r.json()
        usage = data.get("usage", {})
        return CompletionResponse(
            text=data["choices"][0]["message"].get("content", "") or "",
            model=req.model,
            provider=self.name,
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )

    def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        r = self._client.post("/embeddings", json={"model": model, "input": texts})
        r.raise_for_status()
        return [d["embedding"] for d in r.json()["data"]]
