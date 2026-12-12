"""Tiny TTL cache. Scenario s001 replaces it with Redis for session tokens."""
from __future__ import annotations

import time


class TTLCache:
    def __init__(self, ttl_s: float = 60.0) -> None:
        self.ttl_s = ttl_s
        self._d: dict[str, tuple[float, object]] = {}

    def get(self, key: str) -> object | None:
        hit = self._d.get(key)
        if not hit:
            return None
        exp, value = hit
        if exp < time.time():
            del self._d[key]
            return None
        return value

    def set(self, key: str, value: object) -> None:
        self._d[key] = (time.time() + self.ttl_s, value)

    def invalidate(self, key: str) -> None:
        self._d.pop(key, None)
