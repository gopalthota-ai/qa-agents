import { useMemo, useState } from "react";
import { Badge, Bullets, Card, ErrorLine, Table, nice, useApi } from "../ui";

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

      <Card title="In short">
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
