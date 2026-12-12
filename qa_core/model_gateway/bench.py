"""`qa bench models`: structured-output validity, latency and tok/s per candidate (plan §12, §16)."""
from __future__ import annotations

import json
import time
from pathlib import Path

from pydantic import BaseModel, Field

from .base import ChatMessage, CompletionRequest, GatewayError
from .gateway import ModelGateway, _extract_json


class _ImpactProbe(BaseModel):
    changed_symbols: list[str]
    risk_level: str = Field(pattern="^(low|medium|high|critical)$")
    affected_capabilities: list[str]
    rationale: str


PROBES = [
    ("A PR changes `auth/session.py::refresh_token` to cache tokens in Redis for 10 minutes. List changed symbols, "
     "risk level, affected quality capabilities (ids like tenant_isolation, cache_performance) and a one-line rationale."),
    "A PR adds an Alembic migration dropping column `orders.legacy_status`. Summarize as structured output.",
    "A PR bumps `fastapi` from 0.110 to 0.115 and `pydantic` to 2.9. Summarize as structured output.",
    "A PR changes a React component `InvoiceTable.tsx` to paginate server-side. Summarize as structured output.",
    "A PR adds a feature flag `new_checkout` wrapping the checkout endpoint. Summarize as structured output.",
]


def bench_models(gw: ModelGateway, provider: str, models: list[str], n: int = 10, out: Path | None = None,
                 think: bool | None = False) -> dict:
    prov = gw.provider(provider)
    schema = _ImpactProbe.model_json_schema()
    report: dict = {"provider": provider, "n_per_model": n, "think": think, "models": {}}
    for model in models:
        ok = 0
        lat: list[int] = []
        tps: list[float] = []
        errors: list[str] = []
        for i in range(n):
            prompt = PROBES[i % len(PROBES)]
            req = CompletionRequest(model=model, messages=[
                ChatMessage(role="system", content="You are a software quality engineer. Answer with JSON only."),
                ChatMessage(role="user", content=prompt)], json_schema=schema, temperature=0.1, think=think)
            try:
                resp = prov.complete(req)
                _ImpactProbe.model_validate_json(_extract_json(resp.text))
                ok += 1
                lat.append(resp.latency_ms)
                if resp.completion_tokens and resp.latency_ms:
                    tps.append(resp.completion_tokens / (resp.latency_ms / 1000))
            except (GatewayError, ValueError) as e:
                errors.append(str(e)[:200])
        report["models"][model] = {
            "validity": ok / n if n else 0,
            "p50_latency_ms": sorted(lat)[len(lat) // 2] if lat else None,
            "mean_tokens_per_s": round(sum(tps) / len(tps), 1) if tps else None,
            "errors": errors[:3],
        }
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"generated_at": time.time(), **report}, indent=2))
    return report
