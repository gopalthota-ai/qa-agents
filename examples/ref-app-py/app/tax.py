"""Tax rate lookup from an external tax service, with a hard timeout and a safe fallback (resilience scenario s031 removes the timeout)."""
from __future__ import annotations

import os

import httpx

from .observability import incr

DEFAULT_RATE_BPS = 0  # no tax when the service is not configured or unavailable
TIMEOUT_S = 0.3


def tax_rate_bps(region: str) -> int:
    url = os.environ.get("TAX_SERVICE_URL")
    if not url:
        return DEFAULT_RATE_BPS
    try:
        r = httpx.get(f"{url}/rate", params={"region": region}, timeout=TIMEOUT_S)
        r.raise_for_status()
        return int(r.json().get("rate_bps", DEFAULT_RATE_BPS))
    except (httpx.HTTPError, ValueError):
        incr("tax.fallback")
        return DEFAULT_RATE_BPS
