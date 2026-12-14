import { useState } from "react";
import { post } from "../api";
import { Badge, Card, ErrorLine, JobRunner, Table, short, useApi } from "../ui";

const TABS = ["overview", "changes", "executions", "releases", "defects", "patches"];

export function Product({ pid, tab, canWrite }: { pid: string; tab: string; canWrite: boolean }) {
  return (
    <>
      <h1>{pid}</h1>
      <div className="tabs">
        {TABS.map((t) => (
          <a key={t} href={`#/p/${pid}/${t}`} className={t === tab ? "active" : ""}>
            {t}
          </a>
        ))}
      </div>
      {tab === "overview" && <Overview pid={pid} />}
      {tab === "changes" && <Changes pid={pid} canWrite={canWrite} />}
      {tab === "executions" && <Executions pid={pid} />}
      {tab === "releases" && <Releases pid={pid} canWrite={canWrite} />}
      {tab === "defects" && <Defects pid={pid} canWrite={canWrite} />}
      {tab === "patches" && <Patches pid={pid} canWrite={canWrite} />}
    </>
  );
}

function Overview({ pid }: { pid: string }) {
  const { data, error } = useApi<any>(`/products/${pid}`);
  const a = useApi<any>(`/products/${pid}/assessment`);
  const prof = data?.profile;
  return (
    <>
      <ErrorLine error={error} />
      {prof && (
        <Card title="Product profile">
          <dl className="kv">
            <dt>Frameworks</dt><dd>{(prof.frameworks || []).join(", ") || "-"}</dd>
            <dt>Languages (files by tier)</dt><dd>{Object.entries(prof.tiers || {}).map(([k, v]) => `tier ${k}: ${v}`).join(" · ") || "-"}</dd>
            <dt>Endpoints</dt><dd>{prof.endpoints}</dd>
            <dt>Tenancy</dt><dd>{prof.tenancy}</dd>
            <dt>Configuration</dt><dd><code>{JSON.stringify(data.config)}</code></dd>
          </dl>
        </Card>
      )}
      <Card title="Assessment (coverage gaps, risk, blind spots)">
        <ErrorLine error={a.error} />
        {a.data && <pre className="md">{a.data.markdown}</pre>}
      </Card>
    </>
  );
}

function Changes({ pid, canWrite }: { pid: string; canWrite: boolean }) {
  const { data, reload } = useApi<any[]>(`/products/${pid}/packages`);
  const [f, setF] = useState({ base: "HEAD~1", head: "HEAD", title: "", profile: "quick", use_llm: true });
  return (
    <>
      {canWrite && (
        <Card title="Analyze a change">
          <div className="form">
            <input value={f.base} onChange={(e) => setF({ ...f, base: e.target.value })} placeholder="base ref" />
            <input value={f.head} onChange={(e) => setF({ ...f, head: e.target.value })} placeholder="head ref" />
            <input value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} placeholder="title" />
            <select value={f.profile} onChange={(e) => setF({ ...f, profile: e.target.value })}>
              {["quick", "standard", "deep"].map((p) => <option key={p}>{p}</option>)}
            </select>
            <label title="Use the configured AI models when reachable; otherwise rules only">
              <input type="checkbox" checked={f.use_llm} onChange={(e) => setF({ ...f, use_llm: e.target.checked })} /> Use AI models
            </label>
          </div>
          <JobRunner label="Analyze" start={() => post(`/products/${pid}/changes`, f)} onDone={reload} />
        </Card>
      )}
      <Card title="Quality packages">
        <Table
          cols={["Package", "Title", "Workflow", "Risk", "Cases", "Regression selected", "Created"]}
          rows={(data || []).map((p) => [<a href={`#/p/${pid}/packages/${p.run_id}`}>{p.run_id}</a>, p.title, p.workflow, <Badge v={p.risk} />, p.cases, p.selected, short(p.created_at, 19)])}
        />
      </Card>
    </>
  );
}

function Executions({ pid }: { pid: string }) {
  const { data } = useApi<any[]>(`/products/${pid}/executions`);
  return (
    <Card title="Executions (sandbox, manual, production, fixes)">
      <Table
        cols={["Execution", "Kind", "Environment", "Results", "Passed", "Failed", "Verified", "Release", "When"]}
        rows={(data || []).map((x) => [<a href={`#/p/${pid}/executions/${x.id}`}>{x.id}</a>, x.kind, x.environment, x.results, x.metrics?.passed ?? "-",
          x.metrics?.failed ?? "-", x.metrics?.verified ?? "-", <Badge v={x.release} />, short(x.generated_at, 19)])}
      />
    </Card>
  );
}

function Releases({ pid, canWrite }: { pid: string; canWrite: boolean }) {
  const { data, reload } = useApi<any[]>(`/products/${pid}/releases`);
  const packs = useApi<any>("/settings");
  const [f, setF] = useState({ candidate: "HEAD", since: "", packs: [] as string[] });
  return (
    <>
      {canWrite && (
        <Card title="Assess a release candidate">
          <div className="form">
            <input value={f.candidate} onChange={(e) => setF({ ...f, candidate: e.target.value })} placeholder="candidate ref" />
            <input value={f.since} onChange={(e) => setF({ ...f, since: e.target.value })} placeholder="since (default: last release / tag)" />
            {(packs.data?.policy_packs || []).map((p: string) => (
              <label key={p} className="check">
                <input type="checkbox" checked={f.packs.includes(p)} onChange={(e) => setF({ ...f, packs: e.target.checked ? [...f.packs, p] : f.packs.filter((x) => x !== p) })} />
                {p}
              </label>
            ))}
          </div>
          <JobRunner label="Assess" start={() => post(`/products/${pid}/releases`, { candidate: f.candidate, since: f.since || null, packs: f.packs.length ? f.packs : null })} onDone={reload} />
        </Card>
      )}
      <Card title="Release assessments">
        <Table
          cols={["Record", "Candidate", "Commit", "Decision", "Packs", "Evaluated"]}
          rows={(data || []).map((r) => [<a href={`#/p/${pid}/releases/${r.id}`}>{r.id}</a>, r.candidate_ref, short(r.candidate_sha), <Badge v={r.decision} />, (r.packs || []).join(", "), short(r.evaluated_at, 19)])}
        />
      </Card>
    </>
  );
}

const NEXT: Record<string, string[]> = { draft: ["approved", "rejected"], approved: ["filed", "rejected"], filed: ["closed"], verified: ["closed"] };

function Defects({ pid, canWrite }: { pid: string; canWrite: boolean }) {
  const { data, reload, error } = useApi<any[]>(`/products/${pid}/defects`);
  const [fix, setFix] = useState<Record<string, string>>({});
  const [err, setErr] = useState("");
  return (
    <Card title="Defects">
      <ErrorLine error={error || err} />
      <Table
        cols={["Defect", "Severity", "Status", "Title", "Occurrences", "Actions"]}
        rows={(data || []).map((d) => [
          <code>{d.id}</code>, d.severity, <Badge v={d.status} />, d.title, d.occurrences.length + 1,
          canWrite ? (
            <div className="actions">
              {(NEXT[d.status] || []).map((to) => (
                <button key={to} onClick={() => post(`/defects/${d.id}/transition`, { to }).then(reload).catch((e) => setErr(e.message))}>{to}</button>
              ))}
              {["approved", "filed", "reopened", "fix_proposed"].includes(d.status) && (
                <span className="inline">
                  <input placeholder="fix commit" value={fix[d.id] || ""} onChange={(e) => setFix({ ...fix, [d.id]: e.target.value })} />
                  <JobRunner label="Verify fix" start={() => post(`/defects/${d.id}/verify`, { fix_ref: fix[d.id] || "HEAD" })} onDone={reload} />
                </span>
              )}
            </div>
          ) : "-",
        ])}
        empty="No defects."
      />
    </Card>
  );
}

function Patches({ pid, canWrite }: { pid: string; canWrite: boolean }) {
  const { data, reload } = useApi<any[]>(`/products/${pid}/patches`);
  const [f, setF] = useState({ targets: "", base: "main~1", head: "main" });
  return (
    <>
      {canWrite && (
        <Card title="Land a fix on release branches">
          <div className="form">
            <input value={f.targets} onChange={(e) => setF({ ...f, targets: e.target.value })} placeholder="release-1.0, release-1.1" />
            <input value={f.base} onChange={(e) => setF({ ...f, base: e.target.value })} placeholder="base" />
            <input value={f.head} onChange={(e) => setF({ ...f, head: e.target.value })} placeholder="head" />
          </div>
          <JobRunner label="Run patch workflow" start={() => post(`/products/${pid}/patches`, { ...f, targets: f.targets.split(",").map((s) => s.trim()).filter(Boolean) })} onDone={reload} />
        </Card>
      )}
      <Card title="Patch runs">
        <Table
          cols={["Run", "Fix", "Versions"]}
          rows={(data || []).map((r) => [<code>{r.id}</code>, `${r.base_ref}..${r.head_ref || "worktree"}`,
            <div>{(r.versions || []).map((v: any) => <div key={v.target}>{v.target}: <Badge v={v.recommendation} /> {v.conflicts?.length ? `conflicts: ${v.conflicts.join(", ")}` : ""}</div>)}</div>])}
        />
      </Card>
    </>
  );
}

