import express from "express";
import { router as exportRouter } from "./routes/export.js";
import { router as projects } from "./routes/projects.js";
import { router as tasks } from "./routes/tasks.js";

export const app = express();
app.use(express.json());
app.get("/health", (_req, res) => { res.json({ status: "ok" }); });
app.use(projects);
app.use(tasks);
app.use(exportRouter);
