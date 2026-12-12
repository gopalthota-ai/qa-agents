"""Feature flags: static defaults with per-tenant overrides."""
from __future__ import annotations

DEFAULTS: dict[str, bool] = {"new_checkout": False, "invoice_pagination": True}
TENANT_OVERRIDES: dict[str, dict[str, bool]] = {"t-beta": {"new_checkout": True}}


def is_enabled(flag: str, tenant_id: str | None = None) -> bool:
    if tenant_id and flag in TENANT_OVERRIDES.get(tenant_id, {}):
        return TENANT_OVERRIDES[tenant_id][flag]
    return DEFAULTS.get(flag, False)
