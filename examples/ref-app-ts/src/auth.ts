// Bearer-token sessions, tenant scoping and role checks (Express middleware).
import type { NextFunction, Request, Response } from "express";
import { one } from "./db.js";

export interface Session { userId: string; tenantId: string; role: string }
declare module "express-serve-static-core" { interface Request { session?: Session; tenantId?: string } }

export function requireAuth(req: Request, res: Response, next: NextFunction) {
  const token = (req.header("authorization") || "").replace(/^Bearer /, "");
  const user = one<{ id: string; tenant_id: string; role: string }>("SELECT id, tenant_id, role FROM users WHERE token = ?", [token]);
  if (!user) return res.status(401).json({ error: "unauthenticated" });
  req.session = { userId: user.id, tenantId: user.tenant_id, role: user.role };
  next();
}

export function tenantScope(req: Request, res: Response, next: NextFunction) {
  const asked = req.header("x-tenant-id");
  if (asked && asked !== req.session?.tenantId) return res.status(403).json({ error: "tenant mismatch" });
  req.tenantId = req.session?.tenantId;
  next();
}

export function requireRole(...roles: string[]) {
  return (req: Request, res: Response, next: NextFunction) => {
    if (!req.session || !roles.includes(req.session.role)) return res.status(403).json({ error: "forbidden" });
    next();
  };
}
