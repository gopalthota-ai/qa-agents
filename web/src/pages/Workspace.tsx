import { useState } from "react";
import { api, post } from "../api";
import { Badge, Card, ErrorLine, Table, short, useApi } from "../ui";

export function Waivers({ who }: { who: { name: string; role: string } }) {
  const { data, reload } = useApi<any[]>("/waivers?include_expired=true");
  const [f, setF] = useState({ gate_id: "", owner: "", reason: "", approved_by: who.name, expires_in: "2d", product_id: "" });
  const [err, setErr] = useState("");
  return (
    <>
      <Card title="Waivers">
        <Table
          cols={["Waiver", "Gate", "Product", "Owner", "Approver", "Until", "State", "Reason", ""]}
          rows={(data || []).map((w) => [<code>{w.id}</code>, w.gate_id, w.product_id || "all", w.owner, w.approved_by, short(w.expires_at, 16),
            <Badge v={w.active ? "WAIVED" : "NOT_RUN"} />, w.reason,
            w.active && who.role !== "viewer" ? <button onClick={() => api(`/waivers/${w.id}`, { method: "DELETE" }).then(reload)}>revoke</button> : ""])}
        />
      </Card>
      {who.role !== "viewer" && (
        <Card title="Grant a waiver (you are the approver)">
          <div className="form">
            {(["gate_id", "owner", "product_id", "expires_in"] as const).map((k) => (
              <input key={k} placeholder={k} value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} />
            ))}
            <textarea placeholder="What risk is accepted and why" value={f.reason} onChange={(e) => setF({ ...f, reason: e.target.value })} />
          </div>
          <button onClick={() => post("/waivers", { ...f, product_id: f.product_id || null }).then(() => (setErr(""), reload())).catch((e) => setErr(e.message))}>Grant</button>
          <ErrorLine error={err} />
        </Card>
      )}
    </>
  );
}

export function Jobs() {
  const { data, reload } = useApi<any[]>("/jobs");
  return (
    <Card title="Background jobs" actions={<button onClick={reload}>Refresh</button>}>
      <Table
        cols={["Job", "Kind", "Status", "Created", "Result / error"]}
        rows={(data || []).map((j) => [<code>{j.id}</code>, j.kind, <Badge v={j.status} />, short(j.created_at, 19), j.error || JSON.stringify(j.result || "").slice(0, 200)])}
      />
    </Card>
  );
}

export function Benchmarks() {
  const { data, error } = useApi<Record<string, any>>("/benchmarks");
  return (
    <>
      <ErrorLine error={error} />
      {Object.entries(data || {}).map(([name, agg]) => (
        <Card key={name} title={name}>
          <Table
            cols={["Metric", "Value"]}
            rows={Object.entries(agg || {}).filter(([k]) => !["thresholds", "results", "failed", "errors", "seeded_not_executable"].includes(k)).map(([k, v]) => [k, typeof v === "object" ? JSON.stringify(v) : String(v)])}
          />
        </Card>
      ))}
    </>
  );
}

export function Settings() {
  const { data, error } = useApi<any>("/settings");
  return (
    <>
      <ErrorLine error={error} />
      <Card title="Model routing (local-first; providers are configurable)">
        <Table cols={["Role", "Provider", "Model"]} rows={Object.entries(data?.models || {}).map(([r, m]: [string, any]) => [r, m.provider, m.model])} />
      </Card>
      <Card title="Environments">
        <Table cols={["Id", "Class", "Base URL", "Allowed safety classes"]} rows={(data?.environments || []).map((e: any) => [e.id, e.env_class, e.base_url, (e.allowed_safety_classes || []).join(", ")])} />
      </Card>
      <Card title="Policy packs"><p>{(data?.policy_packs || []).join(", ")}</p></Card>
    </>
  );
}
