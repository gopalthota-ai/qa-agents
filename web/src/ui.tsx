import { ReactNode, useEffect, useState } from "react";
import { api, Json, waitJob } from "./api";

export function useApi<T = Json>(path: string | null, deps: unknown[] = []): { data: T | null; error: string; reload: () => void } {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [n, setN] = useState(0);
  useEffect(() => {
    if (!path) return;
    let live = true;
    api<T>(path).then((d) => live && (setData(d), setError(""))).catch((e) => live && setError(String(e.message || e)));
    return () => {
      live = false;
    };
  }, [path, n, ...deps]); // eslint-disable-line react-hooks/exhaustive-deps
  return { data, error, reload: () => setN((x) => x + 1) };
}

const STATE_CLASS: Record<string, string> = {
  PASS: "ok", RELEASE: "ok", VERIFIED: "ok", FRESH: "ok", succeeded: "ok", verified: "ok", MANDATORY: "bad",
  FAIL: "bad", BLOCKED: "bad", CONTRADICTED: "bad", STALE: "warn", INCOMPATIBLE: "bad", UNTRUSTED: "bad", failed: "bad", reopened: "bad",
  HOLD: "warn", NOT_RUN: "warn", UNVERIFIED: "warn", RECOMMENDED: "warn", CONDITIONAL: "info", UNKNOWN: "warn", WAIVED: "info",
  running: "info", queued: "info", draft: "info", approved: "info", ERROR: "bad", NOT_APPLICABLE: "muted",
  COVERED: "info", PARTIAL: "warn", NOT_COVERED: "bad", UNTESTABLE: "warn", REVISE: "warn", REJECT: "bad",
  P1: "bad", P2: "warn", P3: "info", HIGH: "bad", MEDIUM: "warn", LOW: "ok",
  PASSED: "ok", FAILED: "bad", NOT_DESIGNED: "bad", NOT_AUTOMATED: "warn", critical: "bad", high: "warn", medium: "info", low: "muted",
};

export const Badge = ({ v }: { v?: string | null }) => <span className={`badge ${STATE_CLASS[v || ""] || "muted"}`}>{v || "-"}</span>;

export function Card({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="card">
      <header>
        <h2>{title}</h2>
        <div>{actions}</div>
      </header>
      {children}
    </section>
  );
}

export const ErrorLine = ({ error }: { error: string }) => (error ? <p className="error">{error}</p> : null);

export function JobRunner({ label, start, onDone }: { label: string; start: () => Promise<Json>; onDone?: (j: Json) => void }) {
  const [job, setJob] = useState<Json>(null);
  const [error, setError] = useState("");
  const busy = job && ["queued", "running"].includes(job.status);
  return (
    <div className="jobrunner">
      <button
        disabled={!!busy}
        onClick={async () => {
          setError("");
          try {
            const j = await start();
            setJob(j);
            const done = await waitJob(j.id, setJob);
            onDone?.(done);
          } catch (e) {
            setError(String((e as Error).message || e));
          }
        }}
      >
        {busy ? "Running…" : label}
      </button>
      {job && (
        <div className="joblog">
          <Badge v={job.status} /> <code>{job.id}</code>
          {job.error && <p className="error">{job.error}</p>}
          {job.log?.length > 0 && <pre>{job.log.slice(-8).join("\n")}</pre>}
        </div>
      )}
      <ErrorLine error={error} />
    </div>
  );
}

export function Table({ cols, rows, empty = "Nothing yet." }: { cols: string[]; rows: ReactNode[][]; empty?: string }) {
  if (!rows.length) return <p className="muted">{empty}</p>;
  return (
    <table>
      <thead>
        <tr>{cols.map((c) => <th key={c}>{c}</th>)}</tr>
      </thead>
      <tbody>
        {rows.map((r, i) => (
          <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>
        ))}
      </tbody>
    </table>
  );
}

export const short = (s?: string | null, n = 10) => (s ? s.slice(0, n) : "-");

/** Readable name for a graph node id: `symbol:backend.app.api.admin.list_users` -> `list_users (backend.app.api.admin)`. */
export function nice(id?: string | null): string {
  if (!id) return "-";
  if (id.startsWith("proposed:")) return nice(id.slice(9));
  const i = id.indexOf(":");
  if (i < 0) return id;
  const kind = id.slice(0, i);
  const rest = id.slice(i + 1);
  if (kind === "endpoint") return rest;
  if (kind === "test") {
    const [path, name] = rest.split("::");
    return name ? `${name} (${path})` : path;
  }
  if (kind === "symbol" || kind === "component") {
    const ts = rest.lastIndexOf(":");
    if (ts > 0) return `${rest.slice(ts + 1)} (${rest.slice(0, ts)})`;
    const dot = rest.lastIndexOf(".");
    return dot > 0 ? `${rest.slice(dot + 1)} (${rest.slice(0, dot)})` : rest;
  }
  if (kind === "table") return `table ${rest}`;
  if (kind === "dependency") return `${rest} (outside service)`;
  if (kind === "boundary") return `${rest} boundary`;
  if (kind === "file") return rest;
  return rest;
}

export const Bullets = ({ items, empty = "None." }: { items: ReactNode[]; empty?: string }) =>
  items.length ? <ul className="bullets">{items.map((x, i) => <li key={i}>{x}</li>)}</ul> : <p className="muted">{empty}</p>;
