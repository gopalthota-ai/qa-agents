// SQLite in memory (sql.js, no native build). Schema and seed data for two tenants.
import initSqlJs, { Database, SqlValue } from "sql.js";

const SQL = await initSqlJs();
let db: Database = new SQL.Database();

export function query<T = Record<string, unknown>>(sql: string, params: SqlValue[] = []): T[] {
  const stmt = db.prepare(sql);
  stmt.bind(params);
  const rows: T[] = [];
  while (stmt.step()) rows.push(stmt.getAsObject() as T);
  stmt.free();
  return rows;
}

export function one<T = Record<string, unknown>>(sql: string, params: SqlValue[] = []): T | undefined {
  return query<T>(sql, params)[0];
}

export function run(sql: string, params: SqlValue[] = []): void {
  db.run(sql, params);
}

export function reset(): void {
  db = new SQL.Database();
  db.run(`CREATE TABLE tenants (id TEXT PRIMARY KEY, name TEXT, plan TEXT);
          CREATE TABLE users (id TEXT PRIMARY KEY, tenant_id TEXT, email TEXT, role TEXT, token TEXT);
          CREATE TABLE projects (id TEXT PRIMARY KEY, tenant_id TEXT, name TEXT, archived INTEGER DEFAULT 0);
          CREATE TABLE tasks (id TEXT PRIMARY KEY, tenant_id TEXT, project_id TEXT, title TEXT, status TEXT, assignee TEXT);`);
  run("INSERT INTO tenants (id, name, plan) VALUES ('acme', 'Acme', 'enterprise'), ('globex', 'Globex', 'starter')");
  run(`INSERT INTO users (id, tenant_id, email, role, token) VALUES
       ('u1', 'acme', 'admin@acme.test', 'admin', 'tok-acme-admin'), ('u2', 'acme', 'member@acme.test', 'member', 'tok-acme-member'),
       ('u3', 'acme', 'viewer@acme.test', 'viewer', 'tok-acme-viewer'), ('u4', 'globex', 'admin@globex.test', 'admin', 'tok-globex-admin')`);
  run("INSERT INTO projects (id, tenant_id, name) VALUES ('p1', 'acme', 'Website'), ('p2', 'acme', 'Mobile'), ('p9', 'globex', 'Secret plan')");
  run(`INSERT INTO tasks (id, tenant_id, project_id, title, status, assignee) VALUES
       ('t1', 'acme', 'p1', 'Design home page', 'open', 'u2'), ('t2', 'acme', 'p1', 'Ship pricing', 'done', 'u1'),
       ('t9', 'globex', 'p9', 'Acquire Acme', 'open', 'u4')`);
}

reset();
