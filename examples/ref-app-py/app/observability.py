"""Request ids and a minimal in-process metrics counter."""
from __future__ import annotations

import uuid
from collections import Counter

from fastapi import Request

METRICS: Counter[str] = Counter()


async def request_context(request: Request, call_next):
    request.state.request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
    METRICS[f"http.{request.method}"] += 1
    response = await call_next(request)
    response.headers["x-request-id"] = request.state.request_id
    return response


def incr(name: str, n: int = 1) -> None:
    METRICS[name] += n
