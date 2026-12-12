"""CSV export of invoices for a tenant. Scenario s006 removes the tenant filter here (seeded leak)."""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse

from .db import get_db
from .tenants import TenantContext, require_role

router = APIRouter(prefix="/export", tags=["export"])


def export_invoices_csv(tenant_id: str) -> str:
    rows = get_db().query("SELECT id, order_id, customer_id, total_cents FROM invoices WHERE tenant_id = ?", (tenant_id,))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "order_id", "customer_id", "total_cents"])
    for r in rows:
        w.writerow([r["id"], r["order_id"], r["customer_id"], r["total_cents"]])
    return buf.getvalue()


@router.get("/invoices.csv", response_class=PlainTextResponse)
def export_invoices(ctx: TenantContext = Depends(require_role("admin"))) -> str:
    return export_invoices_csv(ctx.tenant_id)
