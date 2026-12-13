# Automation & regression execution (Phase 3, MVP)

A quality package (Phase 2) becomes executed, verified evidence: generated tests and the regression selection run
inside the Execution Kernel's Docker sandbox, failures are classified, test defects are repaired within bounds,
product defects are drafted, and the policy gates decide the release from attested manifests.

```
quality package -> plan (graph facts) -> plugin.discover -> generate (templates, T4 for the rest) -> validate -> dry-run
      -> prepare image (network only here) -> kernel job (/src read-only, no egress) -> normalize results
      -> classify (rules, T2) -> bounded repair (diff checker) -> verify (report-backed) -> TestEdits (approval) -> defects
      -> gates per test capability -> release decision
```

`qa automate run <product> --package <json> [--env local-dev] [--mode skeleton|full] [--no-llm] [--plugin pytest ...]`

## Plugins (`plugins/`)

| Plugin | Discovers | Generates | Executes |
|---|---|---|---|
| pytest | conftest fixtures, client fixture, identities (tenant + role from fixture names/emails), requirements, Python version | one test per (case, endpoint) from templates; LLM-authored tests in `full` mode when no template applies | `python:<ver>-slim` image with the project's requirements; `/src` copied to a writable work dir; JSON + JUnit reports |
| vitest | package.json with vitest, test roots | `*.qa.test.ts` skeletons for impacted exported TS symbols | `node:20-slim` with the project's dependencies pre-installed in the image; JSON reporter |
| playwright | playwright project, UI routes from the graph | API specs through `request`, UI route specs, harness smoke | official Playwright image; opt-in (`--playwright`), needs an environment `base_url` |
| k6 | — | workload model per affected cohort + smoke script | `grafana/k6`; planning + smoke only in this phase (`--k6`) |

Every plugin implements `plugins/_sdk/protocol.py` (`discover → generate → validate → dry_run → prepare → build_job →
normalize`). Shared helpers: `conventions` (fixture/identity discovery), `images.ensure_image` (content-hashed images,
built once), `shell.copy_tree` (tolerates the tar warning macOS bind mounts raise), `tscheck` (tree-sitter TS syntax).

### Templates encode policies, not guesses

| Capability | Template asserts |
|---|---|
| tenant_isolation / multi_tenant_data | arranges one row per tenant through a graph-derived writer endpoint (the POST whose `WRITES` reach the table nearest to the GET's handler), then: both tenants get 200, the row sets are disjoint, and the check is **not vacuous** (an empty-for-both result fails as DATA_ISSUE). When the product selects tenants with a header (`Header(...)` parameter matching `tenant|org_id|account_id|workspace_id`), a second test sends a foreign value and expects refusal. |
| authentication | unauthenticated request → 401/403 |
| authorization | the weakest discovered identity not in the endpoint's roles → 403 |
| negative / boundary / fuzz | wrong-typed and empty payloads → 400/422 |
| contract / api_consumer_impact | response fields consumed by clients stay present |
| feature_flag_states | both flag states keep the endpoint healthy (monkeypatched defaults) |
| public credential endpoints | unknown credentials → 400/401/403/422 (a happy path cannot be synthesized without credentials) |
| api / smoke / regression / idempotency | happy path through a creator endpoint for path ids; when a path parameter cannot be obtained, the test asserts only "no 5xx" and says so in its docstring |

Generated tests carry a `# qa-trace: case=… capability=… nodes=…` header; the validator rejects tests without
assertions and tests with skip/xfail markers.

## After execution

- **Failure classifier** (`execution/classifier.py`): `PRODUCT_DEFECT | TEST_DEFECT | ENVIRONMENT_FAILURE | DATA_ISSUE |
  INFRASTRUCTURE_FAILURE | FLAKY | UNKNOWN`. Rules match the crash line first and the full traceback (which quotes
  test source) only as a fallback; a generated, non-policy assertion that fails on first contact is UNKNOWN, never
  PRODUCT_DEFECT; the T2 model may refine UNKNOWN but can never produce PASS. UNKNOWN failures hold the release.
- **Bounded repair** (`execution/repair.py`): TEST_DEFECTs in generated files get at most `--max-repairs` (2) LLM
  repairs; the diff checker blocks removed/weakened assertions, widened status sets or timeouts, added 5xx, skips,
  `it.only`, weak matchers, swallowed exceptions and removed qa-trace headers.
- **Verifier v1** (`execution/verifier.py`): every result must be backed by a machine report entry (pytest JSON,
  JUnit, vitest, playwright, k6); PASS without a backing entry is UNVERIFIED, PASS contradicted by the report or
  without assertions is CONTRADICTED. Only VERIFIED results feed gates.
- **Defects** (`execution/defects.py`, `policies/defects.yaml`): PRODUCT_DEFECTs become drafts with severity by the
  failing test's capability (tenant_isolation → S1), RCA hypotheses from the graph (handler → changed symbols),
  deduplication by normalized message, and redacted observed output.
- **TestEdits** (`execution/edits.py`): nothing is written to the repository until approved: `qa edits list|show|approve|reject|apply`.
- **Redaction** (`qa_core/security/redact.py`): bearer tokens, cookies, passwords, JWTs, cloud keys and URL credentials
  are masked in every result message and defect before they leave the sandbox.
- **Gates**: evaluated per test capability (a job running tests for several capabilities cannot fail every gate with
  one unrelated failure); a failed or errored result whose evidence is unusable blocks instead of disappearing.

## Benchmarks

| Command | Measures | Dev baseline |
|---|---|---|
| `qa bench regression [--all]` | executes the selection and the full suite per scenario in the sandbox: selection false-negative rate, seeded-defect detection, compile/execution rates | `benchmarks/baselines/dev-regression.md`: 32 scenarios, 0 selection misses, detection 1.0 on executable seeded defects, compile 1.0, execution 0.91 |
| `qa bench classifier` | classifier accuracy on `benchmarks/dev/failures/` (42 labelled outputs) | 1.0 (the dataset and the rules were written together; the held-out split is the real test) |
| `qa bench repairs` | diff checker on `benchmarks/dev/repairs/` (14 prohibited, 6 allowed) | 100% prohibited blocked, 100% allowed passed |

Four seeded defects are declared `detectable_by_execution: false` with the reason in the scenario (migration not run
by the fixture's tests, worker loop without a surface, backport conflict, salt change on a fresh database); they are
listed in the report and are not counted as detected. Phase 4 adds the executions that catch them: migration round trips (s002), the
executable patch workflow (s010), and chaos (s031) and secret scanning (s032) for the later scenarios. See `docs/enterprise-execution.md`.

## Safety properties exercised

- Generated code never runs on the host: `/src` is mounted read-only, the container has no network, runs as a non-root
  user, and copies the source into a writable work dir; images are built once with network, never at run time.
- The host must share the workspace with the Docker daemon (on macOS: under `$HOME`); an unshared path fails fast
  with a reason instead of hanging.
- Evidence is hashed and bound to the head SHA in an attested manifest; gates reject untrusted, stale or
  incompatible evidence.
