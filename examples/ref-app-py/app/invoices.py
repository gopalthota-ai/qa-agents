"""Invoices: list with server-side pagination (behind the invoice_pagination flag) and issue."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from .billing import issue_invoice
from .db import get_db
from .flags import is_enabled
from .models import InvoiceOut, Page
from .tenants import TenantContext, get_tenant

router = APIRouter(prefix="/invoices", tags=["invoices"])


def _out(row) -> InvoiceOut:
    return InvoiceOut(id=row["id"], orderId=row["order_id"], customerId=row["customer_id"], totalCents=row["total_cents"])


@router.get("", response_model=Page)
def list_invoices(page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=200),
                  ctx: TenantContext = Depends(get_tenant)) -> Page:
    db = get_db()
    total = db.one("SELECT COUNT(*) AS n FROM invoices WHERE tenant_id = ?", (ctx.tenant_id,))["n"]
    if is_enabled("invoice_pagination", ctx.tenant_id):
        rows = db.query("SELECT * FROM invoices WHERE tenant_id = ? ORDER BY issued_at LIMIT ? OFFSET ?",
                        (ctx.tenant_id, size, (page - 1) * size))
    else:
        rows = db.query("SELECT * FROM invoices WHERE tenant_id = ? ORDER BY issued_at", (ctx.tenant_id,))
    return Page(items=[_out(r) for r in rows], page=page, size=size, total=total)


@router.post("/from-order/{order_id}", response_model=InvoiceOut, status_code=201)
def invoice_order(order_id: str, ctx: TenantContext = Depends(get_tenant)) -> InvoiceOut:
    order = get_db().one("SELECT id FROM orders WHERE id = ? AND tenant_id = ?", (order_id, ctx.tenant_id))
    if order is None:
        raise HTTPException(404, "order not found")
    iid = issue_invoice(order_id, ctx.tenant_id)
    return _out(get_db().one("SELECT * FROM invoices WHERE id = ?", (iid,)))
