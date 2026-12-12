"""Orders: tenant-scoped CRUD."""
from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, Depends, HTTPException

from .db import get_db
from .models import OrderCreate, OrderOut
from .observability import incr
from .tenants import TenantContext, get_tenant, require_role

router = APIRouter(prefix="/orders", tags=["orders"])
VALID_TRANSITIONS = {"new": {"paid", "cancelled"}, "paid": {"shipped", "refunded"}, "shipped": set(), "cancelled": set(),
                     "refunded": set()}


def _row_to_out(row) -> OrderOut:
    return OrderOut(id=row["id"], customer_id=row["customer_id"], amount_cents=row["amount_cents"], status=row["status"])


@router.post("", response_model=OrderOut, status_code=201)
def create_order(body: OrderCreate, ctx: TenantContext = Depends(get_tenant)) -> OrderOut:
    oid = f"o-{uuid.uuid4().hex[:8]}"
    get_db().execute(
        "INSERT INTO orders (id, tenant_id, customer_id, amount_cents, status, created_at) VALUES (?, ?, ?, ?, 'new', ?)",
        (oid, ctx.tenant_id, body.customer_id, body.amount_cents, time.time()))
    incr("orders.created")
    return _row_to_out(get_db().one("SELECT * FROM orders WHERE id = ?", (oid,)))


@router.get("", response_model=list[OrderOut])
def list_orders(ctx: TenantContext = Depends(get_tenant)) -> list[OrderOut]:
    rows = get_db().query("SELECT * FROM orders WHERE tenant_id = ? ORDER BY created_at", (ctx.tenant_id,))
    return [_row_to_out(r) for r in rows]


@router.get("/{order_id}", response_model=OrderOut)
def get_order(order_id: str, ctx: TenantContext = Depends(get_tenant)) -> OrderOut:
    row = get_db().one("SELECT * FROM orders WHERE id = ? AND tenant_id = ?", (order_id, ctx.tenant_id))
    if row is None:
        raise HTTPException(404, "order not found")
    return _row_to_out(row)


@router.post("/{order_id}/transition/{status}", response_model=OrderOut)
def transition_order(order_id: str, status: str, ctx: TenantContext = Depends(require_role("admin", "ops"))) -> OrderOut:
    row = get_db().one("SELECT * FROM orders WHERE id = ? AND tenant_id = ?", (order_id, ctx.tenant_id))
    if row is None:
        raise HTTPException(404, "order not found")
    if status not in VALID_TRANSITIONS.get(row["status"], set()):
        raise HTTPException(409, f"cannot move {row['status']} -> {status}")
    get_db().execute("UPDATE orders SET status = ?, legacy_status = ? WHERE id = ?", (status, row["status"], order_id))
    return _row_to_out(get_db().one("SELECT * FROM orders WHERE id = ?", (order_id,)))
