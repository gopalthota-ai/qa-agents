import express, { Request, Response } from "express";
import { one, query, run } from "../db.js";
import { requireAuth, requireRole, tenantScope } from "../auth.js";
import { isEnabled } from "../flags.js";
import { notifyAssignee } from "../notify.js";

export const router = express.Router();
const STATUSES = ["open", "in_progress", "done"];

function listTasks(req: Request, res: Response) {
  res.json(query("SELECT id, project_id, title, status, assignee FROM tasks WHERE tenant_id = ? ORDER BY id", [req.tenantId!]));
}

async function createTask(req: Request, res: Response) {
  const { project_id, title, assignee } = req.body || {};
  const project = one("SELECT id FROM projects WHERE id = ? AND tenant_id = ?", [project_id, req.tenantId!]);
  if (!project) return res.status(404).json({ error: "project not found" });
  const id = `t${Date.now().toString(36)}${Math.floor(Math.random() * 1000)}`;
  run("INSERT INTO tasks (id, tenant_id, project_id, title, status, assignee) VALUES (?, ?, ?, ?, 'open', ?)",
      [id, req.tenantId!, project_id, String(title || ""), assignee || null]);
  const notified = assignee ? await notifyAssignee(id, assignee) : false;
  res.status(201).json({ id, status: "open", notified });
}

function setStatus(req: Request, res: Response) {
  const status = String(req.body?.status || "");
  if (!STATUSES.includes(status)) return res.status(400).json({ error: "bad status" });
  run("UPDATE tasks SET status = ? WHERE id = ? AND tenant_id = ?", [status, String(req.params.id), req.tenantId!]);
  res.json({ id: String(req.params.id), status });
}

function bulkClose(req: Request, res: Response) {
  if (!isEnabled("bulk_edit", req.tenantId)) return res.status(404).json({ error: "not available" });
  const ids: string[] = Array.isArray(req.body?.ids) ? req.body.ids : [];
  for (const id of ids) run("UPDATE tasks SET status = 'done' WHERE id = ? AND tenant_id = ?", [id, req.tenantId!]);
  res.json({ closed: ids.length });
}

function deleteTask(req: Request, res: Response) {
  run("DELETE FROM tasks WHERE id = ? AND tenant_id = ?", [String(req.params.id), req.tenantId!]);
  res.status(204).end();
}

router.get("/tasks", requireAuth, tenantScope, listTasks);
router.post("/tasks", requireAuth, tenantScope, requireRole("admin", "member"), createTask);
router.post("/tasks/:id/status", requireAuth, tenantScope, requireRole("admin", "member"), setStatus);
router.post("/tasks/bulk-close", requireAuth, tenantScope, requireRole("admin"), bulkClose);
router.delete("/tasks/:id", requireAuth, tenantScope, requireRole("admin"), deleteTask);
