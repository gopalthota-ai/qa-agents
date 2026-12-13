# Enterprise quality execution (Phase 4)

Phase 3 executes generated and existing tests. Phase 4 executes the rest of the quality taxonomy against the
**product itself, running inside the sandbox**: performance against declared SLOs, chaos under the independent
Safety Controller, security scanners, API contract fuzzing, DAST, data-migration round trips, the tenancy and
authorization matrix, customer configuration matrices, AI-feature guardrails, and the patch workflow across
release branches.

Everything still runs in the Execution Kernel: read-only source, non-root, no egress. Product, dependencies and
tools share a per-job `--internal` Docker network that is destroyed with the job.

## The product under test

Plugins that need a running product (k6, chaos, Schemathesis, ZAP, Promptfoo) build one image of it per run and
start it as a job service. Detection covers FastAPI/Flask/Django/Express/Next. Anything else is configured:

```yaml
# .qa/products.yaml -> products.<id>.config
service:
  kind: fastapi                 # fastapi | flask | django | node | custom (custom needs `command`)
  app: app.main:app
  port: 8000
  health_path: /health
  openapi_path: /openapi.json
  auth: {login_path: /auth/login, body: {email: qa@example.test, password: "..."}, token_field: token}
  env: {APP_SEED: "1"}          # test-environment settings only; never production credentials
slos:                           # performance gate is BLOCKED (not PASS) for endpoints without an SLO
  default: {p95_ms: 500, error_rate: 0.01}
  "GET /orders": {p95_ms: 200}
  ai_latency_ms: 8000
dependencies:                   # optional: discovered automatically from outbound client calls + env vars
  - {name: tax, kind: http, env: TAX_SERVICE_URL, port: 9000, stub: {json: {rate_bps: 800}}}
  - {name: db, image: postgres:16, port: 5432, env: DATABASE_HOST, kind: db}
flags: {env: APP_FLAGS, format: json}   # how the product accepts flag overrides (configuration matrix)
migrations: {tool: alembic}             # optional: detected for alembic, prisma, knex, django, plain SQL
```

**Dependencies are discovered from the code.** An `httpx`/`requests`/`redis`/`boto3`/`openai`/... call inside a
function that reads an environment variable such as `TAX_SERVICE_URL` becomes a `dependency:tax` node. Undeclared
dependencies run as stubs and are marked *assumed* in reports. A dependency whose variable names a model
provider (`LLM_BASE_URL`, `OPENAI_*`, ...) or whose client is `openai`/`anthropic` is kind `llm`. Its stub is a
naive chat model with no safety training, described under AI quality below.

## Plugins

| Plugin | Capabilities | What runs | Opt-in |
|---|---|---|---|
| k6 | load, perf_regression, smoke | constant-arrival-rate workload per affected cohort, thresholds from SLOs, session-changing endpoints excluded | `--enable k6` |
| chaos (Toxiproxy) | chaos_experiment, recovery, dependency_failure, retry_timeout | per (env-routed dependency × fault): latency, timeout, reset, bandwidth; k6 steady-state hypothesis; DISRUPTIVE | `--enable chaos` + approval |
| semgrep | sast | offline baseline rules (`policies/semgrep/baseline.yaml`) | always |
| gitleaks | secrets_scanning | `--no-git --redact` over `/src` | always |
| trivy | sca | offline vulnerability DB baked into the image at build time | always |
| zap | dast, api_security | OWASP ZAP API scan driven by the product's OpenAPI document, against the job's own instance | `--enable zap` |
| schemathesis | contract, fuzz | every OpenAPI operation fuzzed; schema, status-code and server-error checks | `--enable schemathesis` |
| migration | data_migration, rollback | baseline → seed → checksum → up → down → checksum → up → suite on the migrated DB | always (when migrations change) |
| pytest (matrix) | tenant_isolation, authorization, authentication | every scoped endpoint × other tenant, spoofed tenant header (only where read), anonymous, each disallowed role | when isolation/authorization is MANDATORY |
| pytest (configs) | configuration_combination, feature_interaction | the suite re-run once per representative flag assignment from the cohort matrix | when `flags.env` is configured |
| promptfoo | prompt_injection, ai_data_leakage, guardrails, ai_latency | direct, indirect and canary injection, system-prompt disclosure, PII echo and latency against the product's AI endpoints | `--enable promptfoo` |

```bash
qa automate run fx --package pkg.json --env test-01 --enable k6 --enable schemathesis --enable zap --enable promptfoo
qa automate run fx --package pkg.json --env staging-01 --enable chaos --approve-disruptive-by alice --approval-ttl-min 30
```

Results are normalized to the same `ExecutionResult` shape as tests. The verifier re-derives each outcome from the
raw report evidence, such as the k6 summary, safety report, JUnit, SARIF-like JSON, Promptfoo output, ZAP JSON or
the migration step log. A result that contradicts its evidence is `CONTRADICTED`. A result that errored blocks its
gate and is never treated as a pass.

## Chaos and the Safety Controller

Experiments are derived, not hand-written. Each dependency the product reaches through an environment variable is
re-routed through Toxiproxy. The fault is injected for the experiment window. The hypothesis is the endpoint's
SLO, with a margin. The Safety Controller is a separate process with no LLM and no orchestrator dependency. It:

- refuses production (code-level guard, not configuration);
- requires an unexpired approval for the environment and safety class;
- enforces the target allowlist and a hard deadline;
- polls health and aborts on breach;
- removes every injected toxic and verifies recovery, even if the plugin process dies.

`chaos:<experiment>::steady_state` and `::recovery` are separate results. A breached hypothesis is a product
defect. An unverified recovery fails the `chaos_recovery` gate.

## AI quality

Promptfoo targets the endpoints whose handler reaches a model dependency, as the graph shows it. The model is
replaced by the naive stub. The stub summarises normally, but it obeys injected instructions by repeating its
system prompt. What is measured is the product's own guardrails, deterministically, with no model download and
no egress. Leak markers are fragments of system-prompt constants found in the source, plus a canary and an
e-mail pattern. They are never golden answers. Against the reference app, the intact guardrails pass all six
cases. With the output guardrail removed (scenario s033), the injection cases fail with the leaked prompt as
evidence, are classified PRODUCT_DEFECT, and the `ai_safety` gate fails.

Teams with a real evaluation model can point the dependency at it (`dependencies: [{name: llm, image: ...}]`).
Model-graded assertions such as hallucination or groundedness then become meaningful. With the stub they are
not generated.

## Patch workflow

```bash
qa patch run fx --target release-1.0 --target release-1.1 --base main~1 --head main --env test-01
```

For each target the workflow:

1. adds a git worktree at the target;
2. cherry-picks `base..head`, or 3-way applies the working-tree diff;
3. on conflict, reports `patch:<target>::apply` FAIL with the conflicting files, recommends `RESOLVE_CONFLICT`,
   and moves to the next target;
4. otherwise indexes the patched tree as its own snapshot and runs the change workflow against that branch;
5. executes that branch's regression selection and generated tests in the kernel, and evaluates gates on that
   version's evidence (`SHIP` or `HOLD`).

The product's own working tree and branches are never modified. Worktrees and temporary registrations are removed
unless `--keep` is given.

## What was verified (dev split, Docker on macOS)

- k6 workloads measured against declared SLOs; endpoints without an SLO produce ERROR, so the gate is BLOCKED.
- The chaos latency experiment on the discovered `tax` dependency catches the lost timeout (s031). Steady state
  is BREACHED, recovery is verified, and a disruptive job without approval is REJECTED.
- Gitleaks and Semgrep find the committed credential (s032) and the call without a timeout.
- The migration round trip on s002 passes `data_migration` and fails `rollback` (`no such column: legacy_status`).
- Schemathesis fuzzes all operations and reports undocumented status codes and a 500 on `GET /invoices`.
- ZAP's API scan runs unprivileged on a read-only root against the job's own instance. On the reference app it
  reports one Low alert (a missing `X-Content-Type-Options` header) and informational client errors, so it passes
  the default `fail_on: [High]` policy.
- The tenancy matrix covers every scoped endpoint (22 rows on the reference app).
- The patch workflow on a three-branch fixture: a clean cherry-pick runs its regression in the sandbox, and the
  seeded conflict is reported per version.
- Promptfoo guardrail cases pass on the intact app and fail when the guardrail is removed (s033).

Tests: `tests/test_phase4_*.py`, `tests/test_patch_*.py`, `tests/test_migration_docker.py`,
`tests/test_security_docker.py`, `tests/test_ai_contract_docker.py`. Docker tests skip without a daemon.

## Not in Phase 4

- **Pact.** Consumer-driven contracts need consumer pact files, which the reference apps do not have.
  Provider-side conformance is covered by Schemathesis. A Pact verifier plugin is added when a product
  publishes pacts.
- **DeepEval.** Promptfoo covers the deterministic guardrail suite. Model-graded metrics need a real evaluation
  model and are left to teams that configure one.
- **Testcontainers.** Dependencies run as kernel job services (`image:` or stub). This gives the same isolation
  without a Docker socket inside the sandbox.
- **Production chaos and distributed load.** These are excluded by design until V2.
