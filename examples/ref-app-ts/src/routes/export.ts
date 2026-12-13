import express, { Request, Response } from "express";
import { query } from "../db.js";
import { requireAuth, tenantScope } from "../auth.js";

export const router = express.Router();

function exportTasks(req: Request, res: Response) {
  const rows = query<{ id: string; title: string; status: string }>("SELECT id, title, status FROM tasks WHERE tenant_id = ? ORDER BY id", [req.tenantId!]);
  res.type("text/csv").send(["id,title,status", ...rows.map((r) => `${r.id},"${r.title.replace(/"/g, '""')}",${r.status}`)].join("\n"));
}

router.get("/export/tasks.csv", requireAuth, tenantScope, exportTasks);
