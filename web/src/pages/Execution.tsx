import { Badge, Card, ErrorLine, Table, useApi } from "../ui";

// failure causes in plain words; "confirmed" means the evidence established the cause, otherwise it is for triage
const CAUSE: Record<string, [string, string]> = {
  PRODUCT_DEFECT: ["bad", "product defect"], SUSPECTED_PRODUCT_DEFECT: ["bad", "suspected product defect"], CONTRACT_MISMATCH: ["warn", "API differs from its description"],
  TEST_DEFECT: ["info", "test mistake"], DATA_ISSUE: ["info", "missing test data"], ENVIRONMENT_FAILURE: ["warn", "environment problem"],
  INFRASTRUCTURE_FAILURE: ["warn", "infrastructure problem"], SPECIFICATION_GAP: ["warn", "requirement doesn't say"], INCONCLUSIVE: ["warn", "not enough evidence"],
  FLAKY: ["warn", "flaky"], UNKNOWN: ["warn", "needs review"],
};
const ORDER = Object.keys(CAUSE);

export function ExecutionView({ pid, id }: { pid: string; id: string }) {
  const { data: x, error } = useApi<any>(`/products/${pid}/executions/${id}`);
  if (error) return <ErrorLine error={error} />;
  if (!x) return <p className="muted">Loading…</p>;
  const cls: Record<string, any> = Object.fromEntries((x.classifications || []).map((c: any) => [c.test_id, c]));
  const byCause: Record<string, number> = {};
  for (const c of x.classifications || []) byCause[c.failure_class] = (byCause[c.failure_class] || 0) + 1;
  return (
    <>
      <h1>Execution {id}</h1>
      <p className="muted"><a href={`#/p/${pid}/executions`}>← {pid}</a> · environment {x.environment_id} · {x.generated_at?.slice(0, 19)} · release <Badge v={x.release?.decision} /></p>
      {x.coverage_audit && (
        <Card title="Coverage audit">
          <p className="lead"><Badge v={x.release?.decision} /> {x.coverage_audit.recommendation}</p>
          <div className="cols">
            <dl className="kv">
              <dt>Requirements</dt><dd>{x.coverage_audit.requirements}</dd>
              <dt>with scenarios designed</dt><dd>{x.coverage_audit.requirements_designed}</dd>
              <dt>fully exercised</dt><dd>{x.coverage_audit.requirements_exercised}</dd>
              <dt>verified passing</dt><dd>{x.coverage_audit.requirements_verified}</dd>
              <dt>failed</dt><dd>{x.coverage_audit.requirements_failed}</dd>
            </dl>
            <dl className="kv">
              <dt>Critical (P1) kinds of testing</dt><dd>{x.coverage_audit.critical_kinds_verified} of {x.coverage_audit.critical_kinds} verified</dd>
              <dt>Generated tests</dt><dd>{x.coverage_audit.generated_tests}</dd>
              <dt>Tests executed</dt><dd>{x.coverage_audit.executed_tests}</dd>
              <dt>Verified passing</dt><dd>{x.coverage_audit.verified_passing}</dd>
            </dl>
          </div>
          {(x.coverage_audit.gaps || []).length > 0 && (<><h3>Outstanding gaps</h3><ol className="bullets">{x.coverage_audit.gaps.map((g: string, i: number) => <li key={i}>{g}</li>)}</ol></>)}
          {(x.coverage_audit.not_in_this_run || []).length > 0 && (
            <><h3>Planned testing this run doesn't execute</h3><ul className="bullets">{x.coverage_audit.not_in_this_run.map((g: string, i: number) => <li key={i}>{g}</li>)}</ul></>
          )}
        </Card>
      )}
      {x.gates?.length > 0 && (
        <Card title="Gates">
          <Table cols={["Gate", "State", "Reasons"]} rows={x.gates.map((g: any) => [g.gate_id, <Badge v={g.state} />, (g.reasons || []).join("; ").slice(0, 300)])} />
        </Card>
      )}
      {x.mutation && x.mutation.score != null && (
        <Card title="Mutation testing: do the tests catch deliberate defects?">
          <p className="lead">Score {Math.round(x.mutation.score * 100)}%: {x.mutation.killed} of {x.mutation.ran} small defects made in the code behind the
            requirements were caught by a failing test; {x.mutation.survived} went unnoticed.</p>
          <Table cols={["Requirement", "Caught", "Missed defects"]}
            rows={Object.entries(x.mutation.by_requirement || {}).map(([rid, b]: [string, any]) => [rid, `${b.killed} of ${b.mutants}`,
              <ul className="bullets">{(b.survived || []).slice(0, 4).map((d: string, i: number) => <li key={i}><code>{d}</code></li>)}</ul>])} />
        </Card>
      )}
      {x.mutation && x.mutation.score == null && x.mutation.note && <Card title="Mutation testing"><p className="muted">{x.mutation.note}</p></Card>}
      {(x.requirement_coverage || []).length > 0 && (
        <Card title="Requirements: what was actually verified">
          <p className="muted">A requirement is green only when every scenario designed for it ran, its result was verified, and it passed. One failing
            scenario fails the requirement; one that couldn't establish a result blocks it.</p>
          <Table
            cols={["Requirement", "Status", "Designed", "Automated", "Executed", "Verified", "Passed", "Why"]}
            rows={x.requirement_coverage.map((c: any) => [
              <span title={c.text}>{c.requirement_id}</span>, <Badge v={c.status} />, c.designed, c.automated, c.executed, c.verified, c.passed,
              <details className="why">
                <summary>{c.reason}</summary>
                <ul className="bullets">
                  {(c.scenarios || []).map((sc: any) => (
                    <li key={sc.case_id}><Badge v={sc.outcome} /> {sc.case_id}: {sc.title}{sc.cause ? <span className="muted"> ({sc.cause})</span> : null}</li>
                  ))}
                </ul>
              </details>,
            ])}
          />
        </Card>
      )}
      {(x.classifications || []).length > 0 && (
        <Card title="Why tests failed">
          <p className="muted">Each failure's cause is decided on evidence (did the request carry credentials, did the test send the field, did the data exist),
            not on the status code alone. Suspected product defects and anything without enough evidence need a person to triage.</p>
          <div className="chips">
            {ORDER.filter((k) => byCause[k]).map((k) => (
              <span key={k} className={`badge ${CAUSE[k][0]}`}>{byCause[k]} {CAUSE[k][1]}</span>
            ))}
          </div>
        </Card>
      )}
      <Card title={`Results (${x.results?.length || 0})`}>
        <Table
          cols={["Test", "Status", "Cause", "Verifier", "Message"]}
          rows={(x.results || []).map((r: any) => {
            const c = cls[r.test_id];
            return [<code>{r.test_id}</code>, <Badge v={r.status} />,
              c ? (
                <details className="why">
                  <summary><span className={`badge ${CAUSE[c.failure_class]?.[0] || "muted"}`}>{CAUSE[c.failure_class]?.[1] || c.failure_class}</span>
                    {c.confirmed ? <span className="muted"> confirmed</span> : null}</summary>
                  <ul className="bullets">{(c.evidence || []).map((e: string, i: number) => <li key={i}>{e}</li>)}</ul>
                  {!(c.evidence || []).length && <p className="muted">rules: {(c.signals || []).join(", ")}</p>}
                </details>
              ) : r.status === "PASS" ? "" : <span className="muted">-</span>,
              <Badge v={r.verifier_verdict} />, (r.message || "").slice(0, 260)];
          })}
        />
      </Card>
      {x.defects?.length > 0 && (
        <Card title="Defects drafted">
          <Table cols={["Severity", "Title", "Evidence and hypotheses"]} rows={x.defects.map((d: any) => [d.severity, d.title, (d.rca_hypotheses || []).slice(0, 3).join("; ")])} />
        </Card>
      )}
      {x.notes?.length > 0 && <Card title="Notes"><ul>{x.notes.map((n: string, i: number) => <li key={i}>{n}</li>)}</ul></Card>}
    </>
  );
}
