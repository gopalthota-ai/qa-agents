import { useState } from "react";
import { post } from "../api";
import { Badge, Card, ErrorLine, Table, short, useApi } from "../ui";

export function ReleaseView({ pid, id }: { pid: string; id: string }) {
  const { data: r, error } = useApi<any>(`/products/${pid}/releases/${id}`);
  const [replay, setReplay] = useState<any>(null);
  const [showAll, setShowAll] = useState(false);
  if (error) return <ErrorLine error={error} />;
  if (!r) return <p className="muted">Loading…</p>;
  const rows = (r.evidence || []).filter((e: any) => showAll || e.used);
  return (
    <>
      <h1>Release {r.candidate_ref} <Badge v={r.decision} /></h1>
      <p className="muted">
        <a href={`#/p/${pid}/releases`}>← {pid}</a> · candidate {short(r.candidate_sha, 12)} · since {short(r.since_sha, 12)} · policy {r.policy_version}
        {r.packs?.length ? ` + ${r.packs.join(", ")}` : ""} · digest {short(r.digest, 16)}
      </p>
      <Card
        title="Gates"
        actions={
          <button onClick={async () => setReplay(await post(`/products/${pid}/releases/${id}/replay`, {}))}>Replay decision</button>
        }
      >
        {replay && (
          <p className={replay.reproduced ? "okline" : "error"}>
            {replay.reproduced ? `Reproduced: ${replay.decision}` : `Differs: ${replay.diffs.join("; ")}`}
          </p>
        )}
        <Table cols={["Gate", "State", "Reasons"]} rows={(r.gates || []).filter((g: any) => g.state !== "NOT_APPLICABLE").map((g: any) => [g.gate_id, <Badge v={g.state} />, (g.reasons || []).join("; ").slice(0, 360)])} />
        {r.required_actions?.length > 0 && <ul>{r.required_actions.map((a: string, i: number) => <li key={i}>{a}</li>)}</ul>}
      </Card>
      <Card
        title="Evidence judged for this candidate"
        actions={<label className="check"><input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} /> include superseded</label>}
      >
        <Table
          cols={["Test", "Status", "Verifier", "Built", "Freshness", "Why"]}
          rows={rows.map((e: any) => [<code>{e.test_id}</code>, <Badge v={e.status} />, <Badge v={e.verdict} />, short(e.built_sha, 8), <Badge v={e.freshness} />, e.reason])}
        />
      </Card>
      {r.waivers?.length > 0 && (
        <Card title="Waivers in force">
          <Table cols={["Gate", "Owner", "Approver", "Until", "Reason"]} rows={r.waivers.map((w: any) => [w.gate_id, w.owner, w.approved_by, short(w.expires_at, 16), w.reason])} />
        </Card>
      )}
    </>
  );
}
