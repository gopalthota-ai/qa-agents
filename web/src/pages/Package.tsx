import { useMemo, useState } from "react";
import { api, post } from "../api";
import { Badge, Bullets, Card, ErrorLine, JobRunner, Table, nice, useApi } from "../ui";

const ORDER = ["MANDATORY", "RECOMMENDED", "CONDITIONAL", "UNKNOWN", "NOT_APPLICABLE"];
const PLAIN: Record<string, string> = {
  MANDATORY: "must test", RECOMMENDED: "should test", CONDITIONAL: "test if relevant", UNKNOWN: "can't tell yet", NOT_APPLICABLE: "not needed",
};

// Rule texts are written for engineers; say the same thing plainly.
const TOUCHES: Record<string, string> = {
  endpoint: "API endpoints", symbol: "code", component: "UI components", dependency: "an outside service", boundary: "access control",
  table: "database tables", flag: "feature flags", migration: "database migrations", contract: "an API contract",
};
const plainWhy = (t: string) =>
  t.replace(/^[^:]+: positive signal\(s\) in change region \(([^)]*)\)/, (_m, what: string) => {
    const parts = what.split(",").map((w) => w.trim());
    const byKind = parts.some((w) => w === "change_kind" || w === "change");
    const things = parts.filter((w) => w !== "change_kind" && w !== "change").map((w) => TOUCHES[w] || w);
    if (!things.length) return "required for this kind of change";
    return `the change touches ${things.join(" and ")}${byKind ? ", and this kind of change requires it" : ""}`;
  })
    .replace("pinned MANDATORY by organization policy", "always required by your policy")
    .replace("high-risk change: conservative baseline", "required as a safety default for high-risk changes");

// Which generated cases to show first: model-designed scenarios, then access control, then the rest.
const firstCases = (cases: any[]) =>
  [...cases].sort((a, b) => rank(a) - rank(b)).slice(0, 6);
const rank = (c: any) => (c.generated_by === "llm" ? 0 : ["authorization", "authentication"].includes(c.capability_id) ? 1 : 2);

export function PackageView({ pid, run }: { pid: string; run: string }) {
  const { data: p, error } = useApi<any>(`/products/${pid}/packages/${run}`);
  const [filter, setFilter] = useState("MANDATORY");
  const decisions = useMemo(
    () => (p?.applicability?.decisions || []).filter((d: any) => !filter || d.classification === filter)
      .sort((a: any, b: any) => ORDER.indexOf(a.classification) - ORDER.indexOf(b.classification)),
    [p, filter],
  );
  if (error) return <ErrorLine error={error} />;
  if (!p) return <p className="muted">Loading…</p>;
  const counts: Record<string, number> = {};
  for (const d of p.applicability?.decisions || []) counts[d.classification] = (counts[d.classification] || 0) + 1;
  const added = new Set((p.changeset?.contract_changes || []).filter((c: any) => c.kind === "added").map((c: any) => c.endpoint_id));
  const endpoints: string[] = p.impact_summary?.endpoints || [];
  const missing = (p.regression?.decisions || []).filter((d: any) => d.decision === "ADD" && d.test_id.startsWith("proposed:endpoint:"));
  const rerun = (p.regression?.decisions || []).filter((d: any) => ["RUN", "REVIEW", "UPDATE", "EXPAND"].includes(d.decision));
  const files = p.changeset?.files || [];
  return (
    <>
      <h1>{p.changeset?.title || run}</h1>
      <p className="muted"><a href={`#/p/${pid}/changes`}>← {pid}</a> · {p.workflow} analysis · {(p.generated_at || "").slice(0, 16).replace("T", " ")}</p>

      <RunTests pid={pid} run={run} />

      {p.workflow === "feature" && <RequirementSections p={p} />}

      <Card title={p.workflow === "feature" ? "Risk and impact" : "In short"}>
        <p className="lead">Risk <Badge v={p.risk?.level} /> {p.strategy?.summary || ""}</p>
        <div className="cols">
          <div>
            <h3>Why this risk level</h3>
            <Bullets items={p.risk?.reasons || []} />
            <h3>What changed</h3>
            <Bullets items={[
              `${files.length} files, +${p.changeset?.stats?.additions ?? 0} / -${p.changeset?.stats?.deletions ?? 0} lines`,
              ...endpoints.map((e) => <span><code>{nice(e)}</code> {added.has(e) ? <em>new</em> : <em>changed</em>}</span>),
            ]} />
          </div>
          <div>
            <h3>Test these first</h3>
            <Bullets items={firstCases(p.test_cases || []).map((c: any) => c.title)} />
            <h3>Missing tests</h3>
            <Bullets
              items={missing.map((d: any) => <span>No test calls <code>{nice(d.test_id)}</code></span>)}
              empty="Every changed endpoint already has a test."
            />
            <h3>Existing tests to run</h3>
            <p>{rerun.length} of {p.regression?.total_tests ?? 0} ({(p.regression?.decisions || []).filter((d: any) => (d.reasons || []).includes("test added or modified by the change")).length} came with this change)</p>
          </div>
        </div>
      </Card>

      <Card title="Test strategy for this change">
        <div className="cols">
          <div>
            <h3>Objectives</h3>
            <Bullets items={p.strategy?.objectives || []} />
            <h3>Done when</h3>
            <Bullets items={p.strategy?.exit_criteria || []} />
          </div>
          <div>
            <h3>Risks to watch</h3>
            <Bullets items={(p.strategy?.risks || []).slice(0, 8)} />
            <h3>Where to test</h3>
            <Bullets items={p.strategy?.environments || []} />
          </div>
        </div>
      </Card>

      {(p.domain_plans || []).length > 0 && (
        <Card title="Plans by area">
          {(p.domain_plans || []).map((d: any) => (
            <div key={d.domain} className="plan">
              <h3>{String(d.domain).replaceAll("_", " ")} ({(d.items || []).length})</h3>
              <Bullets items={(d.items || []).map((it: any) => <span><strong>{it.title}</strong>{it.detail ? `: ${String(it.detail).slice(0, 220)}` : ""}</span>)} />
            </div>
          ))}
        </Card>
      )}

      <Card title="What the analysis could not see">
        <Bullets items={(p.blind_spots || []).map((b: any) => b.detail || b.kind)} empty="Nothing reported." />
      </Card>

      <Card
        title="Kinds of testing: what is required"
        actions={
          <select value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="">all ({p.applicability?.decisions?.length})</option>
            {ORDER.map((o) => <option key={o} value={o}>{PLAIN[o]} ({counts[o] || 0})</option>)}
          </select>
        }
      >
        <Table
          cols={["Kind of testing", "Decision", "Why"]}
          rows={decisions.map((d: any) => [d.capability_id.replaceAll("_", " "), <span title={d.classification}><Badge v={d.classification} /> {PLAIN[d.classification]}</span>,
            plainWhy(String(d.risk_justification || (d.reasons || []).join("; "))).slice(0, 240)])}
        />
      </Card>

      <Card title={`Test cases (${p.test_cases?.length || 0})`}>
        <Table
          cols={["Case", "Kind", "What to test", "Expected", "Written by"]}
          rows={(p.test_cases || []).slice(0, 100).map((c: any) => [c.id, c.capability_id.replaceAll("_", " "), c.title, (c.expected || []).slice(0, 2).join("; "),
            c.generated_by === "llm" ? "AI model" : "rules"])}
        />
      </Card>

      <Card title={`Existing tests: run ${p.regression?.selected?.length || 0} of ${p.regression?.total_tests || 0}`}>
        <Table
          cols={["Test", "Decision", "Why"]}
          rows={(p.regression?.decisions || []).filter((d: any) => d.decision !== "KEEP").slice(0, 100).map((d: any) => [nice(d.test_id), <Badge v={d.decision} />, (d.reasons || []).join("; ")])}
        />
      </Card>

      <Card title="Changed code">
        <Table
          cols={["What", "Kind", "Change"]}
          rows={(p.changeset?.symbols || []).filter((s: any) => !String(s.path || "").includes("/tests/")).slice(0, 60).map((s: any) => [nice(s.node_id), s.node_type, s.kind])}
        />
      </Card>
    </>
  );
}


// planned coverage only: whether relevant scenarios were designed. What was executed and verified is on the test run's page.
const COVER_TEXT: Record<string, string> = {
  COVERED: "scenarios designed", PARTIAL: "weakly designed", NOT_COVERED: "no scenario designed", UNTESTABLE: "not testable yet",
};

function RequirementSections({ p }: { p: any }) {
  const reqs: any[] = p.requirements || [];
  const traces: Record<string, any> = Object.fromEntries((p.traceability || []).map((t: any) => [t.requirement_id, t]));
  const cases: Record<string, any> = Object.fromEntries((p.test_cases || []).map((c: any) => [c.id, c]));
  const counts: Record<string, number> = {};
  for (const t of p.traceability || []) counts[t.status] = (counts[t.status] || 0) + 1;
  const questions: string[] = [...(p.requirement_review?.questions || []), ...reqs.flatMap((r) => (r.questions || []).map((q: string) => `${r.id}: ${q}`))];
  const byCap: Record<string, number> = {};
  for (const c of p.test_cases || []) if ((c.trace?.requirement_ids || []).length) byCap[c.capability_id] = (byCap[c.capability_id] || 0) + 1;
  const s = p.strategy || {};
  return (
    <>
      <Card title="Requirements at a glance">
        <p className="lead">
          {reqs.length} requirements · {counts.COVERED || 0} with relevant scenarios designed (planned, not yet run)
          {counts.PARTIAL ? ` · ${counts.PARTIAL} weakly covered` : ""}{counts.NOT_COVERED ? ` · ${counts.NOT_COVERED} not covered` : ""}
          {counts.UNTESTABLE ? ` · ${counts.UNTESTABLE} not testable as written` : ""} · {questions.length} questions for the author · audit <Badge v={p.audit?.verdict} />
        </p>
      </Card>

      {p.completeness && (p.completeness.items || []).length > 0 && <CompletenessCard c={p.completeness} reqs={reqs} />}
      {p.business_model && ((p.business_model.states || []).length + (p.business_model.decision_tables || []).length + (p.business_model.invariants || []).length) > 0 &&
        <BusinessModelCard m={p.business_model} />}
      {p.prd_strategy && <PrdStrategyCard st={p.prd_strategy} reqs={reqs} pid={p.product_id} run={p.run_id} />}
      {(p.prd_strategy?.specialists || []).length > 0 && <SpecialistsCard plans={p.prd_strategy.specialists} reqs={reqs} />}

      <Card title="Requirement review">
        {reqs.map((r) => (
          <div key={r.id} className="req">
            <h3>{r.id} · {String(r.kind).replaceAll("_", " ")} {r.testable === false && <span className="badge warn">not testable as written</span>}</h3>
            <p>{r.text}</p>
            <div className="cols">
              <div><strong>Acceptance criteria</strong><Bullets items={r.acceptance || []} /></div>
              <div><strong>Questions for the author</strong><Bullets items={[...(r.ambiguities || []).map((a: string) => `Ambiguous: ${a}`), ...(r.questions || [])]} empty="None." /></div>
            </div>
          </div>
        ))}
        {(p.requirement_review?.questions || []).length > 0 && (<><h3>About the whole document</h3><Bullets items={p.requirement_review.questions} /></>)}
      </Card>

      <Card title="Traceability (semantic audit)">
        <p className="muted">Every link from a requirement to a test case, an existing test or code is checked for relevance. This is planned coverage:
          a requirement is verified only after its tests run (use Generate and run tests, then see "Requirements: what was actually verified" on the run).
          Unrelated links are removed and listed so you can see what was rejected.</p>
        <Table
          cols={["Requirement", "Coverage", "Test cases", "Existing tests", "Code", "Rejected links"]}
          rows={reqs.map((r) => {
            const t = traces[r.id] || { links: [], status: "NOT_COVERED" };
            const rel = (k: string, v = "RELEVANT") => t.links.filter((l: any) => l.kind === k && l.verdict === v);
            return [
              <span title={r.text}>{r.id}</span>,
              <span><Badge v={t.status} /> {COVER_TEXT[t.status]}</span>,
              rel("case").map((l: any) => <div key={l.target} title={cases[l.target]?.title}>{l.target}: {String(cases[l.target]?.title || "").replace(`${r.id}: `, "").slice(0, 60)}</div>),
              [...rel("test"), ...rel("test", "WEAK")].map((l: any) => <div key={l.target} className={l.verdict === "WEAK" ? "muted" : ""} title={l.reason}>{nice(l.target)}{l.verdict === "WEAK" ? " (weak)" : ""}</div>),
              t.links.filter((l: any) => l.kind === "code").slice(0, 4).map((l: any) => <div key={l.target}>{nice(l.target)}</div>),
              t.links.filter((l: any) => l.verdict === "UNRELATED").map((l: any) => <div key={l.target} className="rejected" title={l.reason}>{nice(cases[l.target]?.title || l.target)} — {l.reason}</div>),
            ];
          })}
        />
      </Card>

      {!p.prd_strategy && <Card title="Test plan">
        <div className="cols">
          <div>
            <h3>Scope</h3>
            <Bullets items={[`In: ${reqs.map((r) => r.id).join(", ")}`, ...(s.out_of_scope || []).map((x: string) => `Out: ${x}`)]} />
            <h3>Approach</h3>
            <Bullets items={Object.entries(byCap).sort((a, b) => b[1] - a[1]).map(([cap, n]) => `${cap.replaceAll("_", " ")}: ${n} case${n === 1 ? "" : "s"}`)} />
            <h3>Entry criteria</h3>
            <Bullets items={[...(s.entry_criteria || []), ...(questions.length ? [`${questions.length} open questions answered by the author`] : [])]} empty="Build deployed to a test environment." />
          </div>
          <div>
            <h3>Environments</h3>
            <Bullets items={s.environments || []} />
            <h3>Exit criteria</h3>
            <Bullets items={["Every testable requirement covered by relevant passing tests", ...(s.exit_criteria || []).slice(0, 5)]} />
            <h3>Risks</h3>
            <Bullets items={(s.risks || []).slice(0, 6)} />
          </div>
        </div>
      </Card>}
    </>
  );
}


async function download(pid: string, run: string) {
  const md = await api<string>(`/products/${pid}/packages/${run}/test-strategy`);
  const url = URL.createObjectURL(new Blob([md], { type: "text/markdown" }));
  const a = Object.assign(document.createElement("a"), { href: url, download: `${run}-test-strategy.md` });
  a.click();
  URL.revokeObjectURL(url);
}

function PrdStrategyCard({ st, reqs, pid, run }: { st: any; reqs: any[]; pid: string; run: string }) {
  const kinds: string[] = (st.approach || []).map((a: any) => a.kind);
  return (
    <Card title="Test strategy" actions={<button onClick={() => download(pid, run)}>Download (.md)</button>}>
      <p className="lead"><Badge v={st.risk_level} /> {st.summary}</p>
      <div className="cols">
        <div>
          <h3>Objectives</h3>
          <Bullets items={st.objectives || []} />
        </div>
        <div>
          <h3>Scope</h3>
          <Bullets items={[...(st.scope_in || []).map((x: string) => `In: ${x}`), ...(st.scope_out || []).map((x: string) => `Out: ${x}`)]} />
          {(st.open_questions || []).length > 0 && (<><h3>Open questions</h3><Bullets items={st.open_questions} /></>)}
        </div>
      </div>

      <h3>Approach: kinds of testing</h3>
      <Table
        cols={["Priority", "Kind of testing", "Why it's needed", "How", "For"]}
        rows={(st.approach || []).map((a: any) => [<Badge v={a.priority} />, <strong>{a.kind}</strong>,
          <span>Without it: {a.risk || a.proves}</span>, a.how, a.requirement_ids.join(", ")])}
      />

      <h3>Why each kind of testing is needed</h3>
      <p className="muted">Open one to see the requirement's own words that call for it, what could go wrong without it, and what that would cost.</p>
      {(st.approach || []).map((a: any) => (
        <details key={a.kind} className="why">
          <summary><Badge v={a.priority} /> <strong>{a.kind}</strong>: proves that {a.proves}</summary>
          <div className="whybody">
            <strong>The requirements ask for it</strong>
            <ul className="bullets">
              {(a.reasons || []).map((r: any) => (
                <li key={r.requirement_id}><span title={reqs.find((x) => x.id === r.requirement_id)?.text}>{r.requirement_id}</span>
                  {r.quote ? <>: “{r.quote}”</> : null}{r.signal ? <span className="muted"> ({r.signal})</span> : null}</li>
              ))}
            </ul>
            {a.risk && <><strong>What could go wrong without it</strong><p>{a.risk}.</p></>}
            {a.impact && <><strong>If that reached users</strong><p>{a.impact}.</p></>}
            <strong>How it's tested</strong><p>{a.how}.</p>
            {a.priority_why && <><strong>Priority</strong><p>{a.priority_why}.</p></>}
          </div>
        </details>
      ))}

      {(st.not_included || []).length > 0 && (
        <>
          <h3>Not included, and why</h3>
          <Table cols={["Kind of testing", "Why it's left out", "Add it when"]}
            rows={st.not_included.map((x: any) => [x.kind, x.reason, x.revisit_when])} />
        </>
      )}

      <h3>Top risks</h3>
      <Table cols={["Risk", "Requirements", "How the strategy covers it"]} rows={(st.risks || []).map((r: any) => [r.risk, r.requirement_ids.join(", "), r.mitigation])} />

      <h3>Requirements and kinds of testing</h3>
      <Table
        cols={["Requirement", ...kinds, "Test cases"]}
        rows={reqs.map((r) => [<span title={r.text}>{r.id}</span>, ...kinds.map((k) => ((st.matrix?.[r.id] || []).includes(k) ? "●" : "")), String(st.case_counts?.[r.id] ?? 0)])}
      />

      <div className="cols">
        <div>
          <h3>Test data</h3>
          <Bullets items={st.test_data || []} empty="No special data." />
          <h3>Environments</h3>
          <Bullets items={st.environments || []} />
        </div>
        <div>
          <h3>Entry criteria</h3>
          <Bullets items={st.entry_criteria || []} />
          <h3>Exit criteria</h3>
          <Bullets items={st.exit_criteria || []} />
          <h3>Automation</h3>
          <Bullets items={[`Automated: ${(st.automated || []).join(", ")}`, ...(st.manual || []).map((m: string) => `Manual: ${m}`)]} />
        </div>
      </div>
    </Card>
  );
}


function RunTests({ pid, run }: { pid: string; run: string }) {
  const info = useApi<any>(`/products/${pid}`);
  const [useLlm, setUseLlm] = useState(false);
  const [fuzz, setFuzz] = useState(true);
  const [service, setService] = useState(false);
  const [mutation, setMutation] = useState(false);
  const [done, setDone] = useState<any>(null);
  if (!info.data) return null;
  if (info.data.requirements_only) {
    return (
      <Card title="Generate and run tests">
        <p className="muted">This product has no code yet, so tests can't be generated or run. Use the test strategy and test cases below to plan the work;
          attach the repository on the <a href={`#/p/${pid}/start`}>Start here</a> tab when code exists, then analyse the PRD again.</p>
      </Card>
    );
  }
  return (
    <Card title="Generate and run tests">
      <p>Turns this analysis's test cases into automated tests, runs them with the product's existing tests in an isolated sandbox (a throwaway
        database, outside services stubbed), and sorts every failure into product defects, test problems and missing data.</p>
      <div className="form">
        <label><input type="checkbox" checked={fuzz} onChange={(e) => setFuzz(e.target.checked)} /> Also fuzz the API (slower)</label>
        <label title="Run the same tests over HTTP against the started product, with its real startup, middleware and connection pools">
          <input type="checkbox" checked={service} onChange={(e) => setService(e.target.checked)} /> Also test the running product
        </label>
        <label title="Make small deliberate defects in the code behind each requirement and check that the tests catch them (Python only, slower)">
          <input type="checkbox" checked={mutation} onChange={(e) => setMutation(e.target.checked)} /> Check the tests catch deliberate defects
        </label>
        <label title="Let the AI model write tests no template covers and repair failing ones (slower)">
          <input type="checkbox" checked={useLlm} onChange={(e) => setUseLlm(e.target.checked)} /> Use AI models
        </label>
      </div>
      <JobRunner
        label="Generate and run tests"
        start={() => post(`/products/${pid}/automation`, { package: run, mode: "full", use_llm: useLlm,
          plugins: ["pytest", "vitest", ...(fuzz ? ["schemathesis"] : [])], enable: [...(fuzz ? ["schemathesis"] : []), ...(service ? ["service"] : []), ...(mutation ? ["mutation"] : [])] })}
        onDone={(j) => setDone(j?.result)}
      />
      {done?.execution && <p>Done: <a href={`#/p/${pid}/executions/${done.execution}`}>open the results</a> · release <Badge v={done.release} /></p>}
    </Card>
  );
}


const VERDICT: Record<string, [string, string]> = {
  NEEDED: ["bad", "needed"], BASELINE: ["warn", "baseline only"], NOT_NEEDED: ["muted", "not needed for this PRD"],
};

function SpecialistsCard({ plans, reqs }: { plans: any[]; reqs: any[] }) {
  const [sel, setSel] = useState(plans.find((x) => x.verdict !== "NOT_NEEDED")?.area || plans[0].area);
  const sp = plans.find((x) => x.area === sel) || plans[0];
  const text = (id: string) => reqs.find((r) => r.id === id)?.text;
  const ids = (xs: string[]) => xs.map((id, i) => <span key={id} title={text(id)}>{i ? ", " : ""}{id}</span>);
  return (
    <Card title="Specialist architects">
      <p className="muted">Each specialist reviews the PRD for their own area: a verdict, what the PRD says, a model of the risks, the tests they would run,
        and the questions they would raise with the product owner.</p>
      <div className="tabs small">
        {plans.map((x) => (
          <a key={x.area} className={x.area === sel ? "active" : ""} onClick={() => setSel(x.area)}>
            {x.role.replace(" Architect", "")} <span className={`badge ${VERDICT[x.verdict][0]}`}>{VERDICT[x.verdict][1]}</span>
          </a>
        ))}
      </div>
      <h3>{sp.role}</h3>
      <p className="lead"><span className={`badge ${VERDICT[sp.verdict][0]}`}>{VERDICT[sp.verdict][1]}</span> {sp.verdict_why}.</p>
      <p>{sp.summary}</p>
      {sp.verdict !== "NOT_NEEDED" && (
        <>
          {(sp.findings || []).length > 0 && (<><h3>What the PRD says</h3><Bullets items={sp.findings} /></>)}
          {(sp.model || []).length > 0 && (
            <>
              <h3>{sp.model_title}</h3>
              <Table cols={["", "Detail", "Requirements", "Reference", "Covered by"]}
                rows={sp.model.map((m: any) => [<strong>{m.title}</strong>, m.detail, ids(m.requirement_ids), m.reference, m.test])} />
            </>
          )}
          {(sp.calculations || []).length > 0 && (
            <>
              <h3>Capacity model</h3>
              <Table cols={["", "Value", "Where it comes from"]} rows={sp.calculations.map((c: any) => [<strong>{c.metric}</strong>, c.value, c.basis])} />
            </>
          )}
          <h3>Tests</h3>
          <Table cols={["Priority", "Test", "Why", "How", "When"]}
            rows={(sp.tests || []).map((t: any) => [<Badge v={t.priority} />, <strong>{t.name}</strong>, t.why, t.how, t.stage])} />
          {(sp.gaps || []).length > 0 && (<><h3>Questions for the product owner</h3><Bullets items={sp.gaps} /></>)}
          <div className="cols">
            <div>
              {(sp.environment || []).length > 0 && (<><h3>Environment and data</h3><Bullets items={sp.environment} /></>)}
              {(sp.tools || []).length > 0 && (<><h3>Tools</h3><Bullets items={sp.tools} /></>)}
              {(sp.metrics || []).length > 0 && (<><h3>Metrics to report</h3><Bullets items={sp.metrics} /></>)}
            </div>
            <div>
              {(sp.entry_criteria || []).length > 0 && (<><h3>Entry criteria</h3><Bullets items={sp.entry_criteria} /></>)}
              {(sp.exit_criteria || []).length > 0 && (<><h3>Exit criteria</h3><Bullets items={sp.exit_criteria} /></>)}
              {(sp.assumptions || []).length > 0 && (<><h3>Assumptions</h3><Bullets items={sp.assumptions} /></>)}
            </div>
          </div>
        </>
      )}
    </Card>
  );
}


const KIND_LABEL: Record<string, [string, string, string]> = {
  CONTRADICTION: ["bad", "Contradictions", "Two requirements can't both hold; resolve before testing."],
  OBLIGATION: ["bad", "Possible obligations", "External rules (law, standards, provider policies) that may apply. Confirm with legal or compliance; not the product's requirement until agreed."],
  DERIVED: ["warn", "Derived requirements", "Follow logically from what the PRD says; they are added to the test design of the requirement they come from."],
  QUESTION: ["warn", "Open questions", "The PRD must answer these before the behaviour can be tested."],
  RECOMMENDED: ["info", "Recommendations", "Good practice for this kind of product; the product owner decides."],
  ASSUMPTION: ["muted", "Assumptions", "What the test plan assumes until someone says otherwise."],
};

function CompletenessCard({ c, reqs }: { c: any; reqs: any[] }) {
  const text = (id: string) => reqs.find((r) => r.id === id)?.text;
  return (
    <Card title="What the PRD doesn't say">
      <p className="lead">{c.summary}</p>
      <p className="muted">Found by reviewing the PRD against {c.domains.join(", ")} knowledge. Each item is labelled so general knowledge is never
        presented as your requirement.</p>
      {Object.keys(KIND_LABEL).filter((k) => c.items.some((i: any) => i.kind === k)).map((k) => (
        <div key={k}>
          <h3><span className={`badge ${KIND_LABEL[k][0]}`}>{c.items.filter((i: any) => i.kind === k).length}</span> {KIND_LABEL[k][1]}</h3>
          <p className="muted">{KIND_LABEL[k][2]}</p>
          {c.items.filter((i: any) => i.kind === k).map((i: any) => (
            <details key={i.id} className="why">
              <summary><Badge v={i.severity} /> {i.text}{" "}
                <span className="muted">({i.requirement_ids.map((r: string) => <span key={r} title={text(r)}>{r} </span>)})</span></summary>
              <div className="whybody">
                {i.why && <><strong>Why it matters</strong><p>{i.why}</p></>}
                {(i.scenarios || []).length > 0 && <><strong>Scenarios to test</strong><Bullets items={i.scenarios} /></>}
                {(i.oracles || []).length > 0 && <><strong>How a test can tell</strong><Bullets items={i.oracles} /></>}
                {(i.references || []).length > 0 && <><strong>References</strong><p>{i.references.join(" · ")}</p></>}
                <p className="muted">{i.category} · {i.source}</p>
              </div>
            </details>
          ))}
        </div>
      ))}
    </Card>
  );
}


function BusinessModelCard({ m }: { m: any }) {
  return (
    <Card title="Business model">
      <p className="muted">States, rules and invariants read from the requirements. Each stated transition and each defined rule becomes a test
        case; undefined cells and missing transitions become questions above.</p>
      {(m.states || []).map((sm: any) => (
        <div key={sm.entity}>
          <h3>{sm.entity}: states {sm.states.join(" · ")}{sm.terminal.length ? <span className="muted"> (final: {sm.terminal.join(", ")})</span> : null}</h3>
          <Table cols={["From", "To", "When", "Requirement"]} rows={sm.transitions.map((t: any) => [t.source, t.target, t.trigger, t.requirement_id])} />
        </div>
      ))}
      {(m.decision_tables || []).map((tb: any) => (
        <div key={tb.rule}>
          <h3>Rule: {tb.rule}, by {tb.dimension}</h3>
          <Table cols={[tb.dimension, "Outcome", "Requirement"]}
            rows={tb.rows.map((r: any) => [r.condition, r.defined ? r.outcome : <span className="badge warn">not specified</span>, r.requirement_id || "-"])} />
        </div>
      ))}
      {(m.invariants || []).length > 0 && (
        <><h3>Invariants (must hold after every scenario)</h3>
          <Table cols={["Kind", "Invariant", "Requirement"]} rows={m.invariants.map((iv: any) => [iv.kind, iv.text, iv.requirement_id])} /></>
      )}
    </Card>
  );
}
