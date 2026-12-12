"""Tenant context: every data access is scoped by tenant_id taken from the session."""
from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException

from .auth import Session, current_session
from .db import get_db


@dataclass
class TenantContext:
    tenant_id: str
    plan: str
    region: str
    user_id: str
    role: str


def get_tenant(session: Session = Depends(current_session), x_tenant_id: str | None = Header(default=None)) -> TenantContext:
    if x_tenant_id and x_tenant_id != session.tenant_id:
        raise HTTPException(403, "tenant mismatch")
    row = get_db().one("SELECT id, plan, region FROM tenants WHERE id = ?", (session.tenant_id,))
    if row is None:
        raise HTTPException(404, "unknown tenant")
    return TenantContext(tenant_id=row["id"], plan=row["plan"], region=row["region"],
                         user_id=session.user_id, role=session.role)


def require_role(*roles: str):
    def dep(ctx: TenantContext = Depends(get_tenant)) -> TenantContext:
        if ctx.role not in roles:
            raise HTTPException(403, "insufficient role")
        return ctx
    return dep
