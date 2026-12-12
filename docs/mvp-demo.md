# MVP demo: catch a cross-tenant leak a diff review misses

Ten minutes on a laptop with Docker. Needs `uv`, Docker Desktop (workspace under `$HOME`), optionally Ollama.

```bash
# 1. a copy of the reference app under $HOME, as a git repo
W=$HOME/qa-demo && mkdir -p $W && cp -R examples/ref-app-py $W/fx && git -C $W/fx init -q -b main && git -C $W/fx add -A && git -C $W/fx commit -q -m base
export QA_WORKSPACE=$W/ws && mkdir -p $QA_WORKSPACE && cp examples/cohorts/cohorts.example.yaml $QA_WORKSPACE/cohorts.yaml

# 2. onboard: graph, confidence scores, coverage gaps
uv run qa product onboard $W/fx --product fx

# 3. the "harmless" PR: one line in app/export.py drops the tenant filter from the CSV export query
sed -i '' 's/FROM invoices WHERE tenant_id = ?", (tenant_id,))/FROM invoices", ())/' $W/fx/app/export.py

# 4. plan: impact, risk, cohorts, applicability (tenant_isolation MANDATORY), cases, regression decisions
uv run qa change analyze fx --base HEAD --no-llm --profile standard --title "export perf tweak"

# 5. execute in the sandbox: generated tests + regression selection, classify, verify, defects, gates
uv run qa automate run fx --package $(ls -t $QA_WORKSPACE/products/fx/packages/*.json | head -1) --env local-dev --no-llm --plugin pytest --plugin vitest
```

Expected outcome (deterministic tiers only, no model needed):

- `test_get_export_invoices_csv_tenant_isolation` arranges one invoice per tenant through `POST /checkout`, exports as
  both tenants and **fails**: `rows visible to both tenants`.
- classification `PRODUCT_DEFECT (0.8)`, verifier `VERIFIED`, a drafted **S1 tenant_isolation defect** whose
  root-cause hypothesis names `app.export.export_invoices_csv`, with the bearer token in the output redacted.
- the 11 selected existing tests and the vitest suite pass; gate `tenant_isolation` **FAIL**, release decision
  **BLOCKED**; manifests attested by the runner key.
- generated tests are proposed as TestEdits: `uv run qa edits list`, then `approve` and `apply` to write them into the repo.

Revert the one-line change and rerun step 5: the isolation test passes, `tenant_isolation` is PASS, and the decision
is HOLD only because the smoke and security gates have no evidence yet (NOT_RUN is never a pass).

With Ollama running (`ollama pull qwen3-coder:30b`), drop `--no-llm` to get the Quality Architect strategy, LLM-authored
tests for cases without templates (`--mode full`), the T2 second opinion on UNKNOWN failures, bounded repairs and the
Auditor verdict.
