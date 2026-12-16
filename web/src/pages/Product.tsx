import { useState } from "react";
import { post } from "../api";
import { Badge, Bullets, Card, ErrorLine, JobRunner, Table, nice, short, useApi } from "../ui";

const TABS = ["overview", "requirements", "changes", "executions", "releases", "defects", "patches"];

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
      {tab === "requirements" && <Requirements pid={pid} canWrite={canWrite} />}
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
  const as = a.data?.assessment;
  const tiers = prof?.tiers || {};
  return (
    <>
      <ErrorLine error={error} />
      {prof && (
        <Card title="What qa-agents understood about this product">
          <dl className="kv">
            <dt>Built with</dt><dd>{(prof.frameworks || []).join(", ") || "-"}</dd>
            <dt>API endpoints found</dt><dd>{prof.endpoints}</dd>
            <dt>Files analyzed in depth</dt><dd>{tiers["1"] ?? 0} (Python, TypeScript){tiers["2"] ? ` · ${tiers["2"]} partially` : ""}{tiers["3"] ? ` · ${tiers["3"]} as plain text (docs, config)` : ""}</dd>
            <dt>Customers share one deployment?</dt><dd>{prof.tenancy === "multi-tenant" ? "yes (multi-tenant)" : prof.tenancy === "single-tenant" ? "no (single-tenant)" : prof.tenancy}</dd>
            {as && <dt>Code version</dt>}{as && <dd><code>{String(as.sha || "").slice(0, 10)}</code></dd>}
          </dl>
        </Card>
      )}
      <Strategy pid={pid} />
      <ErrorLine error={a.error} />
      {as && (
        <>
          <Card title="Health check">
            <dl className="kv">
              <dt>Endpoints no test calls over HTTP</dt>
              <dd>
                {as.untested_endpoints} of {as.endpoints}
                <p className="muted">Counts tests that call the API itself. Tests that call functions directly (unit tests) don't count here, so a
                  project with good unit tests can still show every endpoint.</p>
              </dd>
              <dt>Tests linked to the code they test</dt><dd>{Math.round((as.scores?.test_mapping ?? 0) * 100)}%</dd>
              <dt>References resolved</dt><dd>{Math.round((as.scores?.dependency_resolution ?? 0) * 100)}% <span className="muted">(the rest are dynamic calls static analysis can't follow)</span></dd>
            </dl>
            <h3>Suggestions</h3>
            <Bullets items={as.recommendations || []} />
          </Card>
          <Card title="Riskiest code (many callers, few tests)">
            <Table
              cols={["Code", "Risk", "Tests covering it"]}
              rows={(as.risk_heat_map || []).slice(0, 12).map((r: any) => [nice(r.node_id), r.risk.toFixed(2), r.covered_by_tests])}
            />
          </Card>
          <Card title="What the analysis could not see">
            <Bullets items={(as.blind_spots || []).map((b: any) => b.detail || b.kind)} />
          </Card>
          <details className="raw"><summary>Full assessment report (Markdown)</summary><pre className="md">{a.data.markdown}</pre></details>
        </>
      )}
    </>
  );
}

const BANDS: [string, string][] = [["must", "Must have"], ["should", "Should have"], ["when_relevant", "When relevant"], ["unknown", "Can't tell yet"], ["not_needed", "Not needed"]];

function Strategy({ pid }: { pid: string }) {
  const s = useApi<any>(`/products/${pid}/strategy`);
  const [band, setBand] = useState("must");
  const [useLlm, setUseLlm] = useState(true);
  const st = s.data?.strategy;
  const names: Record<string, string> = Object.fromEntries((st?.areas || []).map((a: any) => [a.capability_id, a.name]));
  const counts: Record<string, number> = {};
  for (const a of st?.areas || []) counts[a.priority] = (counts[a.priority] || 0) + 1;
  const generate = (
    <div className="form">
      <label title="Use the configured AI models when reachable; otherwise rules only">
        <input type="checkbox" checked={useLlm} onChange={(e) => setUseLlm(e.target.checked)} /> Use AI models
      </label>
      <JobRunner label={st ? "Regenerate" : "Generate test strategy"} start={() => post(`/products/${pid}/strategy`, { use_llm: useLlm })} onDone={s.reload} />
    </div>
  );
  if (!st) {
    return (
      <Card title="Test strategy">
        <p>Which kinds of testing this product needs, in priority order, and why. It takes a few seconds without AI models, about a minute with them.</p>
        {generate}
      </Card>
    );
  }
  return (
    <>
      <Card title="Test strategy" actions={generate}>
        {!s.data.current && <p className="warnline">The code has changed since this strategy was made. Regenerate to update it.</p>}
        <p className="lead">{st.summary}</p>
        <h3>Where to start</h3>
        <ol className="bullets">
          {st.focus.map((f: any, i: number) => (
            <li key={i}>
              <strong>{f.title}</strong>: {f.why}
              <div className="chips">{f.capability_ids.map((c: string) => <span key={c} className="chip">{names[c] || c}</span>)}</div>
            </li>
          ))}
        </ol>
        <p className="muted">Code <code>{String(st.sha).slice(0, 10)}</code> · {st.generated_by === "rules+llm" ? "priorities written by the AI model from the rules' decisions" : "rules only"} · {short(st.generated_at, 16).replace("T", " ")}</p>
      </Card>
      <Card
        title="Every kind of testing, decided"
        actions={
          <select value={band} onChange={(e) => setBand(e.target.value)}>
            {BANDS.map(([k, label]) => <option key={k} value={k}>{label} ({counts[k] || 0})</option>)}
          </select>
        }
      >
        <Table
          cols={["Kind of testing", "Area", "Why"]}
          rows={(st.areas || []).filter((a: any) => a.priority === band).map((a: any) => [a.name, a.domain.split("_").slice(1).join(" "), a.why])}
          empty="None in this group."
        />
      </Card>
    </>
  );
}

function Requirements({ pid, canWrite }: { pid: string; canWrite: boolean }) {
  const { data, reload } = useApi<any[]>(`/products/${pid}/packages`);
  const [f, setF] = useState({ title: "", text: "", profile: "standard", use_llm: true });
  const [fileMsg, setFileMsg] = useState("");
  const onFile = async (file?: File) => {
    if (!file) return;
    const title = file.name.replace(/\.(md|markdown|txt|pdf|docx)$/i, "");
    setFileMsg("");
    if (/\.(md|markdown|txt)$/i.test(file.name)) {
      const text = await file.text();
      setF((x) => ({ ...x, text, title: x.title || title }));
      return;
    }
    // PDF and Word: the server extracts the text; it lands in the box below so you can check it before analysing
    setFileMsg(`Reading ${file.name}…`);
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      let bin = "";
      for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
      const r = await post<any>(`/products/${pid}/requirements/extract`, { file_name: file.name, content_base64: btoa(bin) });
      setF((x) => ({ ...x, text: r.text, title: x.title || title }));
      setFileMsg(`Read ${r.characters.toLocaleString()} characters from ${file.name}${r.truncated ? " (truncated)" : ""}. Check the text below, then analyze.`);
    } catch (e) {
      setFileMsg(String((e as Error).message || e));
    }
  };
  const rows = (data || []).filter((p) => p.workflow === "feature");
  return (
    <>
      {canWrite && (
        <Card title="Analyze a requirement">
          <p className="muted">Paste a requirement or specification, or choose a file: PDF, Word (.docx), Markdown or text. You get a requirement review, a test strategy and plan,
            test cases traced to each requirement, and which existing tests to run.</p>
          <div className="form">
            <input value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} placeholder="title, e.g. Invoice export" />
            <input type="file" accept=".md,.markdown,.txt,.pdf,.docx,text/markdown,text/plain,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document" onChange={(e) => onFile(e.target.files?.[0])} />
            <select value={f.profile} onChange={(e) => setF({ ...f, profile: e.target.value })}>
              {["quick", "standard", "deep"].map((p) => <option key={p}>{p}</option>)}
            </select>
            <label title="Use the configured AI models when reachable; otherwise rules only">
              <input type="checkbox" checked={f.use_llm} onChange={(e) => setF({ ...f, use_llm: e.target.checked })} /> Use AI models
            </label>
          </div>
          {fileMsg && <p className="muted">{fileMsg}</p>}
          <textarea className="doc" rows={12} value={f.text} onChange={(e) => setF({ ...f, text: e.target.value })}
            placeholder={"PL-1. A user must not be able to create more projects than their plan allows...\nPL-2. ..."} />
          <JobRunner label="Analyze requirement" start={() => post(`/products/${pid}/requirements`, f)} onDone={reload} />
        </Card>
      )}
      <Card title="Requirement analyses">
        <Table
          cols={["Analysis", "Title", "Requirements", "Covered", "Cases", "Created"]}
          rows={rows.map((p) => [<a href={`#/p/${pid}/packages/${p.run_id}`}>{p.run_id}</a>, p.title, p.requirements, `${p.covered} of ${p.requirements}`, p.cases,
            short(p.created_at, 16).replace("T", " ")])}
          empty="No requirement analyses yet."
        />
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
          rows={(data || []).filter((p) => p.workflow !== "feature").map((p) => [<a href={`#/p/${pid}/packages/${p.run_id}`}>{p.run_id}</a>, p.title, p.workflow, <Badge v={p.risk} />, p.cases, p.selected, short(p.created_at, 19)])}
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

