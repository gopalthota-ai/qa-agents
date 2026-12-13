import request from "supertest";
import { beforeEach, describe, expect, it } from "vitest";
import { app } from "../src/app.js";
import { reset } from "../src/db.js";

const admin = { Authorization: "Bearer tok-acme-admin" };
const viewer = { Authorization: "Bearer tok-acme-viewer" };
const globex = { Authorization: "Bearer tok-globex-admin" };
beforeEach(() => reset());

describe("projects", () => {
  it("lists only the caller's tenant", async () => {
    const r = await request(app).get("/projects").set(admin);
    expect(r.status).toBe(200);
    expect(r.body.items.map((p: { id: string }) => p.id)).toEqual(["p1", "p2"]);
  });
  it("creates a project as admin", async () => {
    expect((await request(app).post("/projects").set(admin).send({ name: "API" })).status).toBe(201);
  });
  it("viewers cannot create projects", async () => {
    expect((await request(app).post("/projects").set(viewer).send({ name: "x" })).status).toBe(403);
  });
  it("another tenant's project is not found", async () => {
    expect((await request(app).get("/projects/p1").set(globex)).status).toBe(404);
  });
  it("paginates", async () => {
    const r = await request(app).get("/projects?page=2&size=1").set(admin);
    expect(r.body.items.map((p: { id: string }) => p.id)).toEqual(["p2"]);
  });
});
