"""Checkout: legacy single-step flow, or the new two-step flow behind the new_checkout flag."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from .billing import issue_invoice
from .flags import is_enabled
from .models import OrderCreate
from .orders import create_order
from .tenants import TenantContext, get_tenant

router = APIRouter(prefix="/checkout", tags=["checkout"])


@router.post("", status_code=201)
def checkout(body: OrderCreate, ctx: TenantContext = Depends(get_tenant)) -> dict:
    order = create_order(body, ctx)
    if is_enabled("new_checkout", ctx.tenant_id):
        return {"order_id": order.id, "next": "confirm", "invoice_id": None}
    invoice_id = issue_invoice(order.id, ctx.tenant_id)
    return {"order_id": order.id, "next": "done", "invoice_id": invoice_id}
