import { useState } from "react";
import { post } from "../api";
import { Card, ErrorLine, JobRunner, Table, short, useApi } from "../ui";

export function Products({ canWrite }: { canWrite: boolean }) {
  const { data, error, reload } = useApi<any[]>("/products");
  const [kind, setKind] = useState<"prd" | "code">("prd");
  const [form, setForm] = useState({ product_id: "", repo_url: "", path: "", branch: "" });
  const [msg, setMsg] = useState("");
  const validId = /^[A-Za-z0-9._-]+$/.test(form.product_id);
  return (
    <>
      <Card title="Products">
        <ErrorLine error={error} />
        <Table
          cols={["Product", "Stage", "Built with", "API endpoints", "Code version"]}
          rows={(data || []).map((p) => [
            <a href={`#/p/${p.id}`}>{p.id}</a>,
            p.requirements_only ? "Requirements (no code yet)" : "Code connected",
            p.requirements_only ? "-" : (p.frameworks || []).join(", "),
            p.requirements_only ? "-" : p.endpoints ?? "-",
            p.requirements_only ? "-" : short(p.sha),
          ])}
          empty="No products yet. Add one below: you can start with just a requirements document."
        />
      </Card>
      {canWrite && (
        <Card title="Add a product">
          <p>Start at any stage. With only a PRD you get a requirement review, a test strategy and test cases now; connect the code later to map
            them to it and run tests.</p>
          <div className="choice">
            <label className={kind === "prd" ? "on" : ""}>
              <input type="radio" checked={kind === "prd"} onChange={() => setKind("prd")} />
              <strong>Only requirements so far</strong>
              <span className="muted">PRD or specification stage, no code yet</span>
            </label>
            <label className={kind === "code" ? "on" : ""}>
              <input type="radio" checked={kind === "code"} onChange={() => setKind("code")} />
              <strong>We have code</strong>
              <span className="muted">connect the Git repository</span>
            </label>
          </div>
          <div className="form">
            <input placeholder="product name, e.g. invoicing" value={form.product_id} onChange={(e) => setForm({ ...form, product_id: e.target.value })} />
            {kind === "code" && (
              <>
                <input placeholder="https://github.com/org/repo" value={form.repo_url} onChange={(e) => setForm({ ...form, repo_url: e.target.value })} />
                <input placeholder="or a local path (self-hosted only)" value={form.path} onChange={(e) => setForm({ ...form, path: e.target.value })} />
                <input placeholder="branch (optional)" value={form.branch} onChange={(e) => setForm({ ...form, branch: e.target.value })} />
              </>
            )}
          </div>
          {form.product_id && !validId && <p className="error">Use letters, digits, dot, dash or underscore.</p>}
          {kind === "prd" ? (
            <button
              disabled={!validId}
              onClick={async () => {
                setMsg("");
                try {
                  await post("/products", { product_id: form.product_id, requirements_only: true });
                  location.hash = `#/p/${form.product_id}/requirements`;
                } catch (e) {
                  setMsg(String((e as Error).message || e));
                }
              }}
            >
              Create and add a PRD
            </button>
          ) : (
            <JobRunner
              label="Connect and analyse the code"
              start={() => post("/products", Object.fromEntries(Object.entries(form).filter(([, v]) => v)))}
              onDone={reload}
            />
          )}
          <ErrorLine error={msg} />
        </Card>
      )}
    </>
  );
}
