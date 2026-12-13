import { useState } from "react";
import { post } from "../api";
import { Card, ErrorLine, JobRunner, Table, short, useApi } from "../ui";

export function Products({ canWrite }: { canWrite: boolean }) {
  const { data, error, reload } = useApi<any[]>("/products");
  const [form, setForm] = useState({ product_id: "", repo_url: "", path: "", branch: "" });
  return (
    <>
      <Card title="Products">
        <ErrorLine error={error} />
        <Table
          cols={["Product", "Frameworks", "Endpoints", "Tenancy", "Snapshot", "Commit"]}
          rows={(data || []).map((p) => [<a href={`#/p/${p.id}`}>{p.id}</a>, (p.frameworks || []).join(", "), p.endpoints ?? "-", p.tenancy ?? "-", p.snapshot, short(p.sha)])}
          empty="No products yet. Onboard a repository below."
        />
      </Card>
      {canWrite && (
        <Card title="Onboard a repository">
          <div className="form">
            <input placeholder="product id" value={form.product_id} onChange={(e) => setForm({ ...form, product_id: e.target.value })} />
            <input placeholder="https://github.com/org/repo (or leave empty and give a local path)" value={form.repo_url} onChange={(e) => setForm({ ...form, repo_url: e.target.value })} />
            <input placeholder="local path (self-hosted only)" value={form.path} onChange={(e) => setForm({ ...form, path: e.target.value })} />
            <input placeholder="branch (optional)" value={form.branch} onChange={(e) => setForm({ ...form, branch: e.target.value })} />
          </div>
          <JobRunner
            label="Onboard"
            start={() => post("/products", Object.fromEntries(Object.entries(form).filter(([, v]) => v)))}
            onDone={reload}
          />
        </Card>
      )}
    </>
  );
}
