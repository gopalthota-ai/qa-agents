import { useMemo, useState } from "react";
import { Badge, Card, ErrorLine, Table, useApi } from "../ui";

const ORDER = ["MANDATORY", "RECOMMENDED", "CONDITIONAL", "UNKNOWN", "NOT_APPLICABLE"];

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
  return (
    <>
      <h1>{p.changeset?.title || run}</h1>
      <p className="muted"><a href={`#/p/${pid}/changes`}>← {pid}</a> · {p.workflow} · risk <Badge v={p.risk?.level} /> {p.risk?.score}</p>
      <Card title="Impact">
        <dl className="kv">
          <dt>Changed symbols</dt><dd>{(p.changeset?.symbols || []).slice(0, 12).map((s: any) => s.node_id).join(", ") || "-"}</dd>
          <dt>Impacted endpoints</dt><dd>{(p.impact_summary?.endpoints || []).join(", ") || "-"}</dd>
          <dt>Affected cohorts</dt><dd>{(p.cohorts?.affected || []).map((c: any) => `${c.cohort_id} (${c.risk})`).join(", ") || "-"}</dd>
          <dt>Blind spots</dt><dd>{(p.blind_spots || []).map((b: any) => b.description || b).slice(0, 5).join("; ") || "-"}</dd>
        </dl>
      </Card>
      <Card
        title="Applicability across the capability registry"
        actions={
          <select value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="">all ({p.applicability?.decisions?.length})</option>
            {ORDER.map((o) => <option key={o} value={o}>{o} ({counts[o] || 0})</option>)}
          </select>
        }
      >
        <Table
          cols={["Capability", "Classification", "Why", "Confidence"]}
          rows={decisions.map((d: any) => [d.capability_id, <Badge v={d.classification} />, (d.reasons || d.risk_justification || []).toString().slice(0, 240),
            typeof d.confidence === "number" ? d.confidence.toFixed(2) : d.confidence?.recommendation?.toFixed?.(2) ?? "-"])}
        />
      </Card>
      <Card title={`Test design (${p.test_cases?.length || 0} cases)`}>
        <Table
          cols={["Case", "Capability", "Title", "Steps", "Expected"]}
          rows={(p.test_cases || []).slice(0, 100).map((c: any) => [c.id, c.capability_id, c.title, (c.steps || []).length, (c.expected || []).slice(0, 2).join("; ")])}
        />
      </Card>
      <Card title={`Regression: ${p.regression?.selected?.length || 0} of ${p.regression?.total_tests || 0} existing tests selected`}>
        <Table
          cols={["Test", "Decision", "Reasons"]}
          rows={(p.regression?.decisions || []).filter((d: any) => d.decision !== "KEEP").slice(0, 100).map((d: any) => [d.test_id, <Badge v={d.decision} />, (d.reasons || []).join("; ")])}
        />
      </Card>
    </>
  );
}
