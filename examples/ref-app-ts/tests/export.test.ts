import request from "supertest";
import { beforeEach, expect, it } from "vitest";
import { app } from "../src/app.js";
import { reset } from "../src/db.js";

beforeEach(() => reset());

it("exports the caller's tasks as CSV", async () => {
  const r = await request(app).get("/export/tasks.csv").set({ Authorization: "Bearer tok-acme-admin" });
  expect(r.status).toBe(200);
  expect(r.text.split("\n")[0]).toBe("id,title,status");
});
