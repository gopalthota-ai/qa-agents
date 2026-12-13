import express, { Request, Response } from "express";
import { one, query, run } from "../db.js";
import { requireAuth, requireRole, tenantScope } from "../auth.js";

export const router = express.Router();

function listProjects(req: Request, res: Response) {
  const page = Math.max(1, Number(req.query.page || 1));
  const size = Math.min(100, Math.max(1, Number(req.query.size || 20)));
  const rows = query("SELECT id, name, archived FROM projects WHERE tenant_id = ? ORDER BY id LIMIT ? OFFSET ?", [req.tenantId!, size, (page - 1) * size]);
  res.json({ items: rows, page, size });
}

function createProject(req: Request, res: Response) {
  const name = String(req.body?.name || "").trim();
  if (!name) return res.status(400).json({ error: "name required" });
  const id = `p${Date.now().toString(36)}${Math.floor(Math.random() * 1000)}`;
  run("INSERT INTO projects (id, tenant_id, name) VALUES (?, ?, ?)", [id, req.tenantId!, name]);
  res.status(201).json({ id, name });
}

function getProject(req: Request, res: Response) {
  const row = one("SELECT id, name, archived FROM projects WHERE id = ? AND tenant_id = ?", [String(req.params.id), req.tenantId!]);
  if (!row) return res.status(404).json({ error: "not found" });
  res.json(row);
}

function archiveProject(req: Request, res: Response) {
  run("UPDATE projects SET archived = 1 WHERE id = ? AND tenant_id = ?", [String(req.params.id), req.tenantId!]);
  res.json({ archived: true });
}

router.get("/projects", requireAuth, tenantScope, listProjects);
router.post("/projects", requireAuth, tenantScope, requireRole("admin", "member"), createProject);
router.get("/projects/:id", requireAuth, tenantScope, getProject);
router.post("/projects/:id/archive", requireAuth, tenantScope, requireRole("admin"), archiveProject);
