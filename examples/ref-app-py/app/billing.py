"""Billing: turn orders into invoices and compute plan-based fees."""
from __future__ import annotations

import time
import uuid

from .db import get_db
from .observability import incr
from .tax import tax_rate_bps

PLAN_FEE_BPS = {"standard": 250, "enterprise": 100}


def fee_for(plan: str, amount_cents: int) -> int:
    return amount_cents * PLAN_FEE_BPS.get(plan, 250) // 10_000


def issue_invoice(order_id: str, tenant_id: str | None) -> str:
    order = get_db().one("SELECT * FROM orders WHERE id = ?", (order_id,))
    if order is None:
        raise ValueError("order not found")
    tenant = get_db().one("SELECT plan, region FROM tenants WHERE id = ?", (tenant_id,))
    plan = tenant["plan"] if tenant else "standard"
    tax = order["amount_cents"] * tax_rate_bps(tenant["region"] if tenant else "us") // 10_000
    total = order["amount_cents"] + fee_for(plan, order["amount_cents"]) + tax
    iid = f"inv-{uuid.uuid4().hex[:8]}"
    get_db().execute(
        "INSERT INTO invoices (id, tenant_id, order_id, customer_id, total_cents, issued_at) VALUES (?, ?, ?, ?, ?, ?)",
        (iid, tenant_id, order_id, order["customer_id"], total, time.time()))
    incr("billing.invoiced")
    return iid
