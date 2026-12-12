# Product Intelligence Engine (Phase 1)

What the platform knows about a product, how sure it is, and what it cannot see.

## Pipeline

```
discover files (git-aware, skip vendored/generated) → per-file analyzers (Tier 1/2/3) → cross-file resolution
→ graph snapshot (product, branch, sha) → history (churn, co-change) → confidence scores + blind spots
→ product profile (detected, corrected by humans) → product assessment (gaps, risk heat map)
```

| Tier | Languages | What we get |
|---|---|---|
| 1 | Python (`ast`), TypeScript/JavaScript (tree-sitter), SQL | symbols, imports, resolved calls, routes, tables, flags, tests, HTTP consumers, tenant/auth boundaries |
| 2 | any tree-sitter grammar (Go, Java, Rust, Ruby, C#, …) | symbols, raw imports, test functions; **no** reference resolution; dependency-resolution confidence contributes 0 |
| 3 | everything else | file and config nodes only |

Node ids are stable strings: `symbol:app.auth.login`, `endpoint:POST /orders`, `table:orders`, `test:tests/test_auth.py::test_login_ok`,
`flag:new_checkout`, `boundary:tenant`, `migration:migrations/0002_x.py`, `symbol:web/src/api.ts:ApiClient.listInvoices`.

## Confidence scores (never collapsed into one number)

| score | how it is computed |
|---|---|
| knowledge_completeness | tier-weighted share of code files (Tier 1 = 1, Tier 2 = 0.5, Tier 3 = 0), reduced by parse errors |
| dependency_resolution | resolved references / all references (internal, external package, stdlib count as resolved; dynamic receivers and unknown names do not) |
| test_mapping | tests with at least one COVERS edge / tests |
| impact_detection | agreement between static reach from each test and measured coverage (0 until coverage is imported) |
| recommendation | human correction rate on recommendations (0 until Phase 2 produces recommendations) |
| snapshot_fresh | analyzed sha equals current HEAD |

Blind spots are listed on every snapshot and in every report: Tier 2/3 files, parse errors, dynamic dispatch sites,
skipped generated/vendored files, missing coverage, missing runtime traces, unmatched client HTTP calls, no git history.

## Incremental indexing

`qa product refresh <product>` compares file hashes with the latest snapshot, re-analyzes changed files plus their
direct dependants (importers and callers), removes everything deleted files produced, re-resolves against the whole
snapshot and garbage-collects unreferenced shared nodes (tables, flags, packages). An analyzer version bump forces a
full re-index. Each refresh creates a new snapshot; old ones stay queryable.

## Commands

```
qa product onboard <repo> --product <id>      # first snapshot + profile
qa product refresh <id> [--full]              # incremental re-index
qa product coverage <id> --import cov.json    # coverage.py JSON (--show-contexts) or lcov
qa product profile <id> --set tenancy=multi-tenant --set baseline_suites=tests/test_auth.py
qa product assess <id> [--out report.md]      # coverage gaps, risk heat map, blind spots, recommendations
qa graph stats|query|impact|eval-impact|eval-retrieval
```

## Acceptance (reference app, this machine)

| criterion | result |
|---|---|
| onboard < 15 min | ~0.1 s index, ~2 s CLI end to end |
| 20 hand-checked impact queries ≥ 95% | recall 1.0, critical recall 1.0 (`benchmarks/dev/impact/ref-app-py.yaml`) |
| completeness and blind-spot report | in every snapshot and assessment |
| incremental re-index of a 1-file change < 30 s | < 1 s (`tests/test_intelligence.py::test_incremental_reindex_updates_dependants`) |
| retrieval recall@10 ≥ 90% | 1.0 on 16 queries, MRR 0.82 (lexical only) |

Known limits: TS resolution covers ES imports and same-file calls, not path aliases or barrel re-exports; Python
return-type inference is one hop; coverage from lcov gives ratios but no per-test mapping; React Router routes and
cross-service runtime edges are not extracted yet.
