"""Feature flags: static defaults with per-tenant overrides. `REF_APP_FLAGS` (JSON object) overrides the defaults for a whole process,
which is how a test run exercises one customer configuration."""
from __future__ import annotations

import json
import os

DEFAULTS: dict[str, bool] = {"new_checkout": False, "invoice_pagination": True}
TENANT_OVERRIDES: dict[str, dict[str, bool]] = {"t-beta": {"new_checkout": True}}


def _env_overrides() -> dict[str, bool]:
    raw = os.environ.get("REF_APP_FLAGS")
    if not raw:
        return {}
    try:
        return {str(k): bool(v) for k, v in json.loads(raw).items()}
    except (ValueError, AttributeError):
        return {}


def is_enabled(flag: str, tenant_id: str | None = None) -> bool:
    env = _env_overrides()
    if flag in env:
        return env[flag]
    if tenant_id and flag in TENANT_OVERRIDES.get(tenant_id, {}):
        return TENANT_OVERRIDES[tenant_id][flag]
    return DEFAULTS.get(flag, False)
