import request from "supertest";
import { beforeEach, describe, expect, it } from "vitest";
import { app } from "../src/app.js";
import { reset } from "../src/db.js";

const admin = { Authorization: "Bearer tok-acme-admin" };
const member = { Authorization: "Bearer tok-acme-member" };
const globex = { Authorization: "Bearer tok-globex-admin" };
beforeEach(() => reset());

describe("tasks", () => {
  it("creates a task in an own project", async () => {
    const r = await request(app).post("/tasks").set(member).send({ project_id: "p1", title: "Write docs" });
    expect(r.status).toBe(201);
    expect(r.body.status).toBe("open");
  });
  it("cannot create a task in another tenant's project", async () => {
    expect((await request(app).post("/tasks").set(globex).send({ project_id: "p1", title: "x" })).status).toBe(404);
  });
  it("members cannot delete tasks", async () => {
    expect((await request(app).delete("/tasks/t1").set(member)).status).toBe(403);
  });
  it("bulk close is available for acme (flag override)", async () => {
    expect((await request(app).post("/tasks/bulk-close").set(admin).send({ ids: ["t1"] })).body.closed).toBe(1);
  });
  it("rejects a spoofed tenant header", async () => {
    expect((await request(app).get("/tasks").set({ ...admin, "x-tenant-id": "globex" })).status).toBe(403);
  });
});
