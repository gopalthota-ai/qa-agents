import { Badge, Card, ErrorLine, Table, useApi } from "../ui";

export function ExecutionView({ pid, id }: { pid: string; id: string }) {
  const { data: x, error } = useApi<any>(`/products/${pid}/executions/${id}`);
  if (error) return <ErrorLine error={error} />;
  if (!x) return <p className="muted">Loading…</p>;
  return (
    <>
      <h1>Execution {id}</h1>
      <p className="muted"><a href={`#/p/${pid}/executions`}>← {pid}</a> · environment {x.environment_id} · {x.generated_at?.slice(0, 19)} · release <Badge v={x.release?.decision} /></p>
      {x.gates?.length > 0 && (
        <Card title="Gates">
          <Table cols={["Gate", "State", "Reasons"]} rows={x.gates.map((g: any) => [g.gate_id, <Badge v={g.state} />, (g.reasons || []).join("; ").slice(0, 300)])} />
        </Card>
      )}
      <Card title={`Results (${x.results?.length || 0})`}>
        <Table
          cols={["Test", "Status", "Verifier", "Message"]}
          rows={(x.results || []).map((r: any) => [<code>{r.test_id}</code>, <Badge v={r.status} />, <Badge v={r.verifier_verdict} />, (r.message || "").slice(0, 260)])}
        />
      </Card>
      {x.defects?.length > 0 && (
        <Card title="Defects drafted">
          <Table cols={["Severity", "Title", "Hypotheses"]} rows={x.defects.map((d: any) => [d.severity, d.title, (d.rca_hypotheses || []).slice(0, 2).join("; ")])} />
        </Card>
      )}
      {x.notes?.length > 0 && <Card title="Notes"><ul>{x.notes.map((n: string, i: number) => <li key={i}>{n}</li>)}</ul></Card>}
    </>
  );
}
