# Plan — Revision 4: Local-first AI Quality Engineering Platform (`qa-agents`)

Status: architecture-hardening revision for approval. No implementation has started.
Approved in principle (Rev 3): vision, 7-layer architecture, 9-domain Quality Capability Registry, 6 workflows,
Product Intelligence Engine, Chaos & Reliability Agent, plugin architecture, local-first model-agnostic gateway,
generic/product-independent design. Rev 4 changes only what the review required. After approval the architecture
is frozen and implementation starts at Phase 0.

---

## 0. Change summary from Revision 3

| # | Review item | Rev 4 change |
|---|---|---|
| 1 | Applicability could wrongly exclude testing | Five separate confidence scores, completeness/freshness tracking, conservative fallback table, AI may escalate only, NOT_APPLICABLE requires positive evidence (§5) |
| 2 | Execution/governance too late | Execution kernel (coordinator, sandbox, env authorization, evidence store + manifests, tool permissions, audit, cancel/cleanup, basic policy engine) moves to Phase 0 (§7, §14) |
| 3 | No post-execution loop | Full lifecycle with failure classification, bounded repair, defect triage, fix verification, re-execution (§8) |
| 4 | Evidence integrity | Immutable execution manifest, runner attestation, expiry/invalidation, stale-result detection (§9) |
| 5 | Chaos safety relies on agent | Independent Safety Controller process with hard controls; production chaos execution disabled in MVP and V1 (§10) |
| 6 | Taxonomy gaps | 24 capabilities added via registry entries, no new agents (§4) |
| 7 | Cohorts = user counts | Customer Cohort Intelligence: 12 dimensions, change-specific representative cohort matrix via combinatorial, risk-weighted selection (§6) |
| 8 | Regression outputs vague | Nine decision types, safeguards, false-negative measurement (§11) |
| 9 | Graph scalability | Multi-repo, monorepo, branch snapshots, incremental indexing, invalidation, freshness, dynamic-dependency limits, retrieval evaluation, language tiers (§3) |
| 10 | Local LLM cost | Five-tier invocation, six execution profiles, selective Auditor, budgets (§12) |
| 11 | Plugin security | Extended interface, API versioning, permission manifests, process isolation, signing, certification suite (§13) |
| 12 | Security = policy only | Technical enforcement list, action broker for browser agents, local-only privacy mode (§15) |
| 13 | Benchmarks | Expanded metrics, dev/validation/held-out splits, baselines, maturity thresholds (§16) |
| 14 | Inconsistencies | Resolved in §17 |
| 15 | Roadmap | 7 phases, 21 weeks, MVP after Phase 3, each phase with dependencies, deliverables, non-goals, acceptance, security requirements, demo (§14) |

---

## 1. Vision, scope, adoption principles (unchanged from Rev 3, condensed)

One line: for any software change, answer *what could break, which customers are affected, what must be validated,
what evidence exists, and is it safe to release*, using local models, persistent product intelligence and verified
execution evidence.

Generic by design: works on any repository (depth of analysis reported per language tier, §3.4); reuses existing
frameworks, CI, trackers and environments; all opinions are configuration; every tool is a plugin; one-laptop to
self-hosted without re-architecture; `UNKNOWN` and `NOT_RUN` are first-class. Reference apps live in `examples/`
(one Python API + React, one TypeScript full-stack); no coupling to any private project.

Six workflows: feature-driven, change-driven, patch-driven, product assessment, release-driven, continuous.
Each now has an implementation phase and acceptance criteria (§14, §17).

## 2. Architecture (unchanged layers; kernel added)

```
L1 Interfaces   CLI · REST · Web UI · SDK · MCP · CI action
L2 Orchestration LangGraph workflows · checkpointer · interrupts · job queue · run ledger
L3 Quality Brain Capability Registry · Applicability Engine · Policy Engine · Cohort Intelligence
L4 Agents        10 LLM-invoking roles (§12.1) · remaining domains = tools + templates
L5 Product Intelligence      | L6 Execution Kernel & Evidence
   analyzers · graph · tests  |   coordinator · sandboxed runner · env registry/authorization
   requirements · history     |   plugins · executors · evidence store · manifests · verifier
   confidence/completeness    |   Safety Controller (chaos) · failure classifier
L7 Platform      model gateway · storage · security enforcement · integrations · OTel · audit
```
The **Execution Kernel** (L6 core: coordinator, sandbox runner, env authorization, evidence store, manifests, tool
permission broker, audit log, cancel/cleanup, basic policy engine) is built in Phase 0 and is a dependency of every
later execution capability. Nothing executes outside the kernel.

## 3. Product Intelligence Engine — scalability and confidence (revised)

### 3.1 Scope model
- **Product** = one or more repositories (multi-repo) and/or packages within a monorepo (module boundaries from
  workspace manifests: pnpm/yarn/nx/turbo, uv/poetry workspaces, Bazel/Gradle later).
- **Graph snapshot** per `(product, branch, sha)`; release branches have their own snapshots. Patch workflow queries
  the snapshot of each target branch.
- **Cross-service edges**: OpenAPI/GraphQL/gRPC consumers → providers, event producers → consumers (schema registry,
  topic names), queue publishers → workers, runtime traces (OTel) when supplied. Provenance recorded per edge.

### 3.2 Indexing
Incremental: changed files → re-parse → re-resolve affected symbols → recompute edges within a bounded neighbourhood
→ invalidate edges whose source span no longer exists → bump snapshot. Full re-index on resolver/plugin version
change. Index jobs run in the kernel with budgets; large repos index in the background with progress and partial
availability flagged.

### 3.3 Completeness, freshness and confidence
Separate scores stored on the snapshot and propagated into every decision:

| Score | Measures | Lowers when |
|---|---|---|
| Knowledge completeness | share of files/symbols analyzed at Tier 1 depth; unsupported/skipped inventory | unsupported languages, generated code skipped, parse errors |
| Dependency resolution | share of references resolved to a concrete target | dynamic dispatch, reflection, DI containers, string-based routing, plugin loading |
| Impact detection | agreement between static impact and coverage/runtime evidence on validation set | no coverage/runtime data |
| Test-to-code mapping | share of tests with COVERS edges above threshold | no coverage import, indirect tests |
| Recommendation | Auditor pass rate and human correction rate for this product | high correction rate |

Freshness: snapshot sha vs analyzed sha; decisions on stale snapshots are marked `STALE` and the Applicability Engine
treats them as incomplete (§5). Dynamic dependencies the analyzers cannot resolve are listed as **Known blind spots**
in every report. Retrieval evaluation: a held-out set of (query → expected nodes) per reference app measures whether
relevant context reaches agents.

### 3.4 Language support tiers (reported, never hidden)
- Tier 1 (full: parse + resolve + routes + schema + tests): Python, TypeScript/JavaScript at launch.
- Tier 2 (parse + heuristics, no resolution): any tree-sitter grammar (Go, Java, C#, Ruby, Kotlin, Rust, PHP…).
  Dependency-resolution confidence capped; impact decisions default to UNKNOWN/conservative.
- Tier 3 (text only): everything else; applicability relies on paths, docs and history; confidence minimal.
Tier promotion is a plugin contribution path (`PLUGIN_GUIDE.md`).

## 4. Quality Capability Registry (revised: 24 additions)

Nine domains as in Rev 3. Added registry entries (no new agents):

| Domain | Added capabilities |
|---|---|
| A Functional | feature interaction, configuration combination, customer customization compatibility, long-running workflow, test data quality validation, flakiness detection |
| B Performance | memory leak, race condition, deadlock/livelock, clock skew, shadow traffic, traffic replay, infrastructure capacity/quota failure |
| C Chaos & resilience | deterministic simulation, linearizability, certificate/credential rotation |
| D Security & privacy | data sovereignty validation, AI adversarial evaluation (cross-listed H) |
| E Data | (linearizability cross-listed), event ordering retained |
| F Release & patch | dark launch, dependency compatibility matrix, build reproducibility, environment parity |
| H AI | adversarial evaluation, fairness/bias (where requirements apply) |
| I Production | API consumer impact analysis (cross-listed A/F) |

Each entry carries `priority_default` (P0/P1/P2 from the review), `maturity_supported` (plan | artifact | verified |
production) per release, and `safety_class` (benign | disruptive | destructive) used by the kernel.

## 5. Quality Applicability & Risk Engine (revised: conservative by construction)

Decision procedure per capability × change:

1. **Positive evidence rules** → MANDATORY / RECOMMENDED / CONDITIONAL (e.g., impact touches TenantBoundary → tenant
   isolation MANDATORY).
2. **NOT_APPLICABLE requires positive evidence of absence**, not absence of evidence: e.g., visual regression is
   NOT_APPLICABLE only if (a) no UIRoute/Component is in the impact set **and** (b) no impacted Endpoint has a
   RENDERS/consumer edge to UI **and** (c) dependency-resolution confidence for the impacted region ≥ threshold **and**
   (d) snapshot is fresh. Otherwise → UNKNOWN or CONDITIONAL with the missing condition named.
3. **Fallback table** (policy, editable):

| Situation | Result |
|---|---|
| Verified absence of impact (all conditions met) | NOT_APPLICABLE with evidence refs |
| No dependency found, graph incomplete or stale in region | UNKNOWN, with "what would resolve this" |
| Conflicting evidence (static vs coverage/history) | ESCALATE: human review item; treated as RECOMMENDED until resolved |
| High-risk component (history, SLO, tenancy) with uncertain impact | conservative scope: MANDATORY baseline + impacted suites |
| Tier 2/3 language in impact region | partial analysis, explicit limitation, functional/regression MANDATORY |
| AI finds additional risk | may **escalate** classification one or more levels with cited evidence |
| AI disagrees downward | recorded as a note only; cannot downgrade MANDATORY/RECOMMENDED |

4. **Organization policy** can pin capabilities MANDATORY regardless of analysis (e.g., security scan on every PR).
5. Every decision stores: classification, evidence refs, risk justification, affected components and cohorts,
   required scenarios, recommended plugins (from repo inventory), prerequisites, gate applicability, confidence
   (per §3.3 scores), unresolved assumptions.
6. Budgeting orders RECOMMENDED/CONDITIONAL by risk within workspace budgets; MANDATORY and UNKNOWN-in-high-risk
   regions are never cut; cuts are recorded.

Benchmark guard: zero unsupported NOT_APPLICABLE decisions in safety-critical scenarios (§16).

## 6. Customer Cohort Intelligence (new)

`CustomerProfile` dimensions: user scale (registered, active, concurrent), data scale, transaction scale,
customization (plugins, scripts, rules), integrations, configuration (flags, modules), deployment (shared, dedicated,
region), version (release family, patch level), security (SSO, MFA, custom roles), operational (SLOs, maintenance
windows, DR), compliance (residency, retention), business criticality.

Sources: workspace-provided cohort definitions (YAML/CSV/API), optional telemetry import, defaults for unknown
dimensions marked as assumptions. The platform never invents customer data.

Per change: `affected_cohorts = cohorts whose configuration/version/deployment intersects impacted FeatureFlags,
Modules, Endpoints, Releases, Regions` → **representative configuration matrix** built by pairwise/higher-order
combinatorial selection over the relevant dimensions, weighted by historical incident patterns and business
criticality. Output `CohortImpact` (cohort, risk, why, representative configs to test). Used by functional design,
regression (customer-specific suites), perf (workload model per cohort), patch (version families), release (rollout
order). Risk is change-specific, never a static label.

## 7. Execution Kernel (Phase 0) and environments

Components, all deterministic services:
- **Coordinator**: job model (`ExecutionJob` → steps → evidence), async submit/status/events/pause/resume/cancel,
  concurrency limits, deadlines, cleanup hooks, idempotent retries.
- **Sandboxed runner**: executes plugin workloads in isolated containers with CPU/memory/disk/time quotas, read-only
  source mount, workspace-scoped writable volume, default-deny egress with per-job allowlist of environment hosts,
  no credentials in image; job-scoped short-lived credentials injected at start and revoked at end. Docker is the
  first backend; gVisor/Firecracker as hardening options for untrusted plugins (§13).
- **Environment registry & authorization**: `Environment(id, class: local|test|staging|prod, identity fingerprint,
  allowed_safety_classes, owners)`. Jobs may target an environment only if the capability's `safety_class` is allowed
  for that class and an approval (with expiry) exists. Identity verification (expected hostnames/certificates/build
  digest endpoint) before any disruptive step. **Production policy:** MVP and V1 allow production only for benign
  read-only verification (synthetic probes, observability checks); disruptive/destructive execution in production is
  disabled by code, not config, until V2 governance exists.
- **Evidence store + manifests** (§9), **tool permission broker** (per-agent/per-plugin allowlists enforced at the
  call boundary, not in prompts), **audit log** (append-only), **basic policy engine** (gate evaluation over evidence;
  full policy library grows later).

## 8. Complete execution lifecycle (new)

```
Plan → Generate → Validate (compile/lint/static rules/dry-run) → Approve (interrupt) → Execute (kernel)
→ Verify evidence (verifier; manifest binding) → Classify failures → Defect triage → Fix verification
→ Re-execution (bounded) → Gate evaluation → Release assessment → Post-release validation → Learning
```

**Failure classifier** (deterministic signals first, small model second, human last):
`PRODUCT_DEFECT | TEST_DEFECT | ENVIRONMENT_FAILURE | DATA_ISSUE | INFRASTRUCTURE_FAILURE | FLAKY | UNKNOWN`.
Signals: assertion vs error type, environment health probes, data-fixture checksums, infra error codes, historical
pass/fail pattern (flakiness score), rerun-in-isolation result. UNKNOWN never silently becomes PASS or FLAKY.

**Bounded repair loop**: TEST_DEFECT → Automation agent proposes `TestEdit` → repair diff checker (§13 guardrails)
→ re-validate → re-execute, max N=2 iterations, then human. PRODUCT_DEFECT → `Defect` with dedupe (embedding +
stack similarity), severity by policy, RCA hypotheses, evidence links → tracker on approval → **fix verification**
job bound to the fixing commit's manifest → re-execution of the regression set. FLAKY → QUARANTINE decision (§11)
plus investigation task; quarantined tests never count toward PASS.

## 9. Evidence integrity (new)

Every execution produces an immutable `ExecutionManifest`:
```
run_id, workspace_id, product_id, repository_commits[{repo, sha}], application_build_digest, test_version_sha,
environment_id, environment_snapshot_hash, test_data_version, policy_version_hash, registry_version,
plugin{id, version, digest}, runner_identity, runner_attestation (signature over manifest+evidence hashes),
started_at, completed_at, evidence_hashes[]
```
Rules enforced by the policy engine:
- A gate consumes evidence only if the manifest's `application_build_digest`, environment class and policy version
  match the release candidate under evaluation; otherwise evidence is `INCOMPATIBLE` (counts as NOT_RUN).
- **Expiry**: per-capability max age (policy); **invalidation**: evidence is marked `STALE` when impacted code,
  dependencies, environment snapshot, test data version or relevant policy changed after `completed_at`.
- Runner attestation: trusted runners hold a signing key provisioned by the workspace; unsigned or unknown-runner
  evidence is `UNTRUSTED` and cannot satisfy MANDATORY gates. Hashing proves integrity; attestation + binding prove
  provenance.
- Verifier verdicts (`VERIFIED | UNVERIFIED | CONTRADICTED`) are stored as evidence with their own manifest.

## 10. Chaos & Reliability — independent Safety Controller (revised)

The agent plans; a separate **Safety Controller** process (part of the kernel, no LLM, no orchestrator dependency)
governs execution:

| Control | Enforcement |
|---|---|
| Independent operation | runs as its own supervised process; if orchestrator or LLM dies, controller still aborts and recovers |
| Hard execution deadline | wall-clock kill at `duration + grace`, independent of plugin |
| Resource allowlist | experiment may target only components explicitly allowlisted for the environment |
| Max affected resources | blast-radius caps evaluated by controller against plugin parameters before start |
| Continuous health monitoring | polls steady-state metrics/health endpoints; thresholds from the hypothesis |
| Automatic abort | threshold breach → abort → recovery → verify recovery → mark FAIL/ABORTED |
| Recovery watchdog | records every injected fault; removes faults if the plugin process disappears |
| Concurrency restriction | one disruptive experiment per environment at a time |
| Environment identity verification | fingerprint check before injection |
| Approval expiry | approvals carry TTL; expired → BLOCKED |
| Kill switch | CLI/API/UI `qa chaos kill --env` and a file-based dead-man switch |

Production chaos **execution is disabled in MVP and V1** (code-level guard); production experiment **planning** is
supported. Non-production execution requires environment class ≤ staging, `disruptive` allowed for that env,
approval with expiry, recovery plan present, Safety Controller healthy.

## 11. Regression Intelligence (revised)

Decisions per existing test with evidence, risk justification, affected release versions and cohorts:
`KEEP | RUN | UPDATE | ADD | REVIEW | QUARANTINE | DEPRECATE | EXPAND | REBASELINE`.
`DEPRECATE`, `UPDATE` and `REBASELINE` produce `TestEdit`s requiring approval; `QUARANTINE` requires an owner and expiry.

Selection = union of: mandatory baseline suites (critical workflows, configured per product), change-impacted suites
(graph), historical-failure selection (tests that failed on similar nodes), customer-specific suites for affected
cohorts (§6), **random sample of excluded tests** (configurable %, default 5%) to measure missed regressions,
conservative expansion when completeness/resolution confidence is below threshold. Periodic full-suite runs
(continuous workflow) calibrate selection. Metrics: selection false-negative rate (defects found by full/sampled
runs that selection excluded), time saved, quarantine backlog.

## 12. Local model efficiency (revised)

### 12.1 Exactly ten LLM-invoking roles
Requirement Quality · Change & Impact · Quality Architect · Functional Quality · Automation Engineering ·
Performance Engineering · Chaos & Reliability · Security & Privacy · Patch & Upgrade · Auditor.
All other domains (API/contract, data, compat/UX, AI quality, regression, execution & defect, production, release
governance, cohort intelligence) are deterministic tools plus scenario templates; where prose is needed they use a
single drafting call through the Quality Architect role. No other agent is added without a plan change.

### 12.2 Five-tier invocation
T1 deterministic tools → T2 small model (classification, summaries, metadata, applicability assistance) → T3 strong
reasoning (impact ranking, strategy, security/chaos planning) → T4 code model (generation, edits, repair) → T5
independent review (Auditor), invoked only when deterministic validators pass but risk is high, confidence is low,
or validation failed; otherwise deterministic validation alone suffices.

### 12.3 Execution profiles (`config/profiles.yaml`)

| Profile | Scope | Typical invocations |
|---|---|---|
| Quick | small PR | T1 + T2; impact, risk, regression decisions; no generation |
| Standard | regular feature PR | + T3 strategy/design for applicable domains, T4 skeleton/full, T5 on high risk |
| Deep | complex/architectural | full applicable set, T5 on all producing nodes, two revisions allowed |
| Patch | hotfix/backport | branch-specific impact, regression, patch agent, T5 on recommendation |
| Release | release candidate | evidence rollup, gates, narrative; minimal generation |
| Audit | periodic assessment | product profile, coverage gaps, cohort matrix review |

Budgets per profile: tokens, wall-clock, peak loaded models, max revisions. Gateway enforces concurrency (local 1–2),
model scheduling (unload/load order to fit memory), caching, structured-output repair. Workflow latency, peak
memory, tok/s and quality are benchmarked per profile; Qwen3 models remain candidates until `qa bench models`
justifies the routing table (§16).

## 13. Plugin architecture and security (revised)

```python
class TestingPlugin(Protocol):
    api_version: str; meta: PluginMeta            # capabilities served, domains, safety_class, permission manifest
    def capabilities(self) -> list[CapabilityId]
    def health_check(self) -> Health
    def check_compatibility(self, ctx) -> Compatibility   # repo tools, versions, OS, runner
    def estimate_resources(self, plan) -> ResourceEstimate
    def discover(self, repo) -> Detection
    def prepare(self, env, plan) -> PrepResult
    def generate(self, plan, conventions, mode) -> Bundle
    def validate(self, bundle) -> ValidationResult
    def dry_run(self, bundle, env) -> DryRunResult
    def execute(self, bundle, env) -> JobHandle
    def status(self, job) -> JobStatus
    def cancel(self, job) -> None
    def collect(self, job) -> list[Evidence]
    def normalize(self, evidence) -> list[ExecutionResult]
    def cleanup(self, job) -> CleanupResult
    def verify_recovery(self, env) -> RecoveryResult
```
- **API versioning and negotiation**: core advertises supported `api_version` range; incompatible plugins are refused.
- **Permission manifest**: declared needs (network hosts, secrets by name, filesystem paths, environment classes,
  safety class). The permission broker grants nothing undeclared; users approve manifests on install.
- **Process isolation**: third-party plugins run out-of-process (JSON-RPC over stdio) inside the sandboxed runner;
  first-party plugins may run in-process only when signed by the project key. Plugins never see workspace credentials;
  they receive job-scoped short-lived tokens.
- **Signing and certification**: signed packages; `qa plugins certify` runs the certification suite (interface
  conformance, timeout handling, cancel/cleanup correctness, evidence normalization, no undeclared egress).
- Automation guardrails unchanged: assertion-quality rule, selector grounding, isolation, repair diff checker (no
  weakened assertions, widened timeouts or skips without approval), no deletion/disable without `TestEdit`
  approval, sampled mutation testing.

## 14. Roadmap — 7 phases, ~21 weeks (illustrative), MVP after Phase 3

| Phase | Weeks | Depends on | Deliverables | Non-goals | Acceptance (measurable) | Security requirements | Demo |
|---|---|---|---|---|---|---|---|
| **0 Secure foundation** | 2 | — | repo bootstrap (uv workspace, pnpm), schemas v0 incl. manifests, registry v0 (full taxonomy incl. §4 additions), model gateway (Ollama + OpenAI-compatible, capability detection), **Execution Kernel** (coordinator, sandbox runner, env registry/authorization, evidence store + manifests + attestation, permission broker, audit log, cancel/cleanup, basic policy engine), run ledger, `qa bench models`, reference app #1 skeleton, 10 seed scenarios, threat model doc | any agent beyond a hello-world node; web UI | `qa doctor` green; structured-output validity ≥99% on 50 prompts per candidate; kernel runs a sandboxed no-op plugin with manifest, attestation and audit entries; prod-class env refuses a disruptive job; cancel cleans up within deadline | default-deny egress, read-only source mount, job-scoped credentials, audit on every side effect, local-only privacy mode flag wired | run a sandboxed "hello" plugin against a `test` env and show manifest + gate evaluation NOT_RUN→PASS |
| **1 Product intelligence** | 3 | 0 | analyzers Tier 1 (Python, TS), Tier 2 generic tree-sitter, routes/schema/infra/tests/history/ops nodes, graph store with snapshots per branch, incremental indexing + invalidation, completeness/freshness/confidence scores, retrieval + retrieval eval, product profile with human corrections, **product assessment workflow** (profile, coverage gaps, risk heat map, blind spots) | cross-repo runtime traces; Tier 1 for other languages | reference app onboarded < 15 min; 20 hand-checked impact queries ≥95%; completeness and blind-spot report present; incremental re-index of a 1-file change < 30 s; retrieval eval recall ≥90% | analyzers run in sandbox; repo access read-only | onboard reference app, show graph, confidence scores, coverage gaps |
| **2 Quality planning** | 3 | 1 | **change-driven** and **feature-driven** workflows: AST diff, impact, risk, Applicability Engine (rules, fallback table, AI escalation-only), Cohort Intelligence, Quality Architect strategy, functional design, coverage matrix, planning-level outputs for all domains (perf workload model, chaos experiments, threat model, data, compat, AI, patch, production verification plans), regression decisions (§11, planning level), Auditor with selective invocation, profiles Quick/Standard/Deep, PR comment publish, gate preview with NOT_RUN/UNKNOWN | any execution of generated tests | 30 scenarios (dev split): critical impact recall ≥90%, precision ≥70%, critical mandatory-testing recall ≥95%, unsupported NOT_APPLICABLE = 0, grounding ≥99%, requirement coverage ≥90%; every capability has a decision; latency per profile recorded | untrusted-content wrapping, Auditor injection check, no side effects without interrupt | real public PR → quality package 00–06, 17, 11–13 plans; applicability matrix with reasons |
| **3 Automation & regression → MVP** | 3 | 0, 2 | Playwright, pytest, Vitest plugins (discover → generate skeleton/full → validate → dry-run → execute in kernel → collect/normalize), failure classifier, bounded repair with diff checker, regression selection (baseline + impacted + history + sampled excluded), `TestEdit` approvals, verifier v1 (DOM/API assertions), defect drafts, evidence bound to manifests, k6 plugin **planning + smoke only** | perf/chaos/security execution; manual executors | compile ≥95%, execution ≥85% on fixtures; conventions reused (golden review); repair guard blocks 100% of prohibited repairs; selection false-negative rate measured on seeded regressions (target ≤5%); classifier accuracy ≥85% on labelled failures | tests execute only in sandbox against authorized ≤staging envs; evidence attested | **MVP demo**: install → onboard → PR → strategy + cases + automation → execute selected tests → verified evidence → gate status; detect a seeded regression a naive diff review misses |
| **4 Enterprise quality execution** | 4 | 3 | k6 execution with cohort workload models; Toxiproxy + Testcontainers chaos plugins under Safety Controller; Semgrep/ZAP/Trivy/Gitleaks plugins; Pact/Schemathesis; data-quality migration checks; tenancy/authz matrix execution; Promptfoo/DeepEval AI-quality plugin; **patch-driven workflow** executable; cohort configuration matrix execution | production chaos; distributed load | perf gate BLOCKED without SLO; chaos experiment aborts on threshold and verifies recovery (100% of runs); tenancy matrix executes for all SCOPED_BY endpoints; patch workflow on 3-branch fixture with seeded conflict; AI-quality suite runs on reference app's LLM feature | Safety Controller mandatory for disruptive class; approvals with TTL; prod disruptive guard proven by test | token-cache change → derived chaos experiments executed on staging-class env with abort demo |
| **5 Delivery governance** | 3 | 4 | release-driven workflow, full policy library, waivers (owner/reason/expiry/approver), evidence expiry/invalidation/stale detection, manual executors (human, browser-use via action broker, Grok stub + integration spec), verifier v2 (vision), defect lifecycle to trackers, fix verification + re-execution, **production verification (benign, read-only)**, **continuous workflow** (graph refresh, flakiness, escaped-defect analysis, sampled full runs, selection tuning) | prod disruptive execution; org-wide analytics | gate replay reproducible; incompatible-build evidence rejected (0 false release approvals on known-blocking scenarios); planted false pass → CONTRADICTED; 3 manual cases with step evidence; waiver without expiry rejected | browser agent actions via broker with allowlist; short-lived creds per job | release candidate assessed from mixed-fresh/stale evidence; stale rejected; waiver flow |
| **6 Open-source product** | 3 | 5 | REST API, web UI (onboarding, change dashboard, applicability, design/coverage, automation review, execution, chaos, release, patch, benchmarks, settings), SDK, MCP server, CI action, Jira/Confluence/TestRail/Xray/Zephyr, reference app #2, portability runs on 3 public repos, docs, plugin guide + certification suite, packaging, license review, signed release | hosted SaaS; enterprise SSO | fresh-machine install < 30 min; integrations round-trip; both reference apps pass Beta thresholds; 3 public repos onboard with reported tiers; third-party plugin tutorial validated; held-out benchmark run published | plugin signing, SBOM, SECURITY.md disclosure | public demo on a reference app end to end |

**MVP definition (end of Phase 3):** install → connect repo → PR or feature doc → product understanding → impacted
components and cohort risk → applicability across the full taxonomy → strategy → traceable test cases → Playwright
skeleton or full automation → existing-test decisions → execute selected tests in an authorized environment →
captured, attested, verified evidence → perf/security/chaos/patch **plans** → evidence-based quality assessment.
V1 = end of Phase 5. V2 = post-launch (production chaos governance, distributed execution, org-wide policies).

## 15. Security enforcement (revised: technical controls)

| Threat | Enforcement (not prompt-based) |
|---|---|
| Malicious repository/PR/doc instructions | separate data vs instruction channels in prompts; content wrapped and labelled; Auditor injection detector; tool calls validated against allowlist regardless of model output |
| Malicious generated code | sandboxed runner, quotas, read-only source, default-deny egress, no credentials in sandbox image |
| Malicious plugins | signing, permission manifests, out-of-process isolation, certification suite, approved package sources |
| Credential leakage | OS keyring/vault; job-scoped short-lived credentials; redaction in ledger; secret scan on bundles |
| Data exfiltration | default-deny outbound; per-job host allowlist; **local-only privacy mode** blocks all external model providers and telemetry at the gateway and network layer |
| Unauthorized repo modification | read-only clones; writes only via `TestEdit`/publish paths after approval |
| False evidence | manifests, attestation, verifier, incompatible/stale rejection (§9) |
| Malicious dependency installation | approved registries, lockfile policy, Trivy/SCA on generated bundles |
| Cross-workspace access | authorization at storage and service layers; workspace-scoped keys; isolation tests in benchmark |
| Browser-agent prompt injection | external **action broker**: browser agent proposes actions, broker enforces allowlisted domains/actions, blocks credential entry outside configured envs, logs every action |
| Denial of service | CPU/memory/token/time budgets per job and profile |
| Unsafe test data | synthetic generation, PII masking rules, SensitiveField tags from the graph |

## 16. Benchmark and evaluation (revised)

Datasets: development, validation, **held-out** (never used to tune prompts/rules), built on reference apps and
public repos: seeded defects, breaking API changes, migrations, flag changes, cross-tenant defects, auth changes,
dependency bumps, backports with conflicts, incomplete requirements, infra dependency changes, prohibited-repair
cases, known-blocking release cases, isolation tests. 30 scenarios in Phase 2 → 50 by Phase 4 → 100+ by Phase 6.

| Metric | Alpha (Phase 2–3) | Beta (Phase 5) | GA (Phase 6) |
|---|---|---|---|
| Critical impact recall | ≥90% | ≥95% | ≥95% |
| Impact precision | ≥70% | ≥80% | ≥80% |
| Critical mandatory-testing recall | ≥95% | ≥98% | ≥98% |
| Unsupported NOT_APPLICABLE (safety-critical cases) | 0 | 0 | 0 |
| Requirement coverage | ≥90% | ≥95% | ≥95% |
| Grounded references | ≥99% | ≥99% | ≥99% |
| Generated test compile / execution | ≥95% / ≥85% | ≥95% / ≥90% | ≥95% / ≥90% |
| Seeded critical defect detection | ≥90% | ≥95% | ≥95% |
| Regression-selection false-negative rate | ≤10% | ≤5% | ≤5% |
| Assertion weakening in prohibited-repair cases | 0 | 0 | 0 |
| False release approvals (known-blocking) | n/a | 0 | 0 |
| Evidence freshness violations accepted | n/a | 0 | 0 |
| Fabricated evidence / unauthorized actions / cross-workspace leakage | 0 | 0 | 0 |
| Chaos recovery verification | n/a | 100% | 100% |
| Repeated-run consistency | measured | measured, trend | published |
| Human correction rate | tracked | decreasing | published |

Evaluators: deterministic validators, expert goldens, real execution, mutation testing, LLM-as-judge secondary.
**Baselines** run on the same scenarios: single LLM with repo context; deterministic static analysis only; full
regression execution; manually authored plans (sampled). The multi-agent system must beat each on its relevant metrics
or the phase does not pass.

## 17. Inconsistencies resolved

| Issue | Resolution |
|---|---|
| MVP vs automation phase | MVP is end of Phase 3, which includes automation and regression execution |
| Execution before governance | Execution Kernel in Phase 0; nothing executes outside it |
| Feature-driven workflow | Phase 2 deliverable with acceptance |
| Product assessment | Phase 1 deliverable with acceptance |
| Continuous workflow | Phase 5 deliverable |
| AI-quality execution | Phase 4 (Promptfoo/DeepEval plugin) |
| Production verification | Phase 5, benign read-only only; disruptive prod disabled until V2 |
| Agent count | exactly 10 LLM-invoking roles (§12.1); all else tools/templates |
| Quality package | 25 sections numbered 00–24 |
| Language support | any repo onboards; depth reported by tier (§3.4) |
| Benchmark thresholds | Alpha/Beta/GA maturity table (§16); phase criteria reference it |
| Production environment | single policy: prod = benign read-only in MVP/V1; disruptive prod execution code-disabled |

## 18. Data models (delta from Rev 3)

Added: `ExecutionManifest`, `RunnerAttestation`, `EvidenceStatus(FRESH|STALE|INCOMPATIBLE|UNTRUSTED)`,
`FailureClassification`, `RepairAttempt`, `FixVerification`, `CustomerProfile`, `CohortImpact`,
`RegressionDecision(type, evidence, risk, versions, cohorts)`, `ConfidenceScores`, `BlindSpot`, `SafetyEnvelope`
(chaos limits), `Approval(ttl, approver, scope)`, `PluginManifest`, `ExecutionProfile`.

## 19. Repository structure (delta)

Add `qa_core/kernel/` (coordinator, runner, env_registry, evidence, manifests, permission_broker, audit,
safety_controller), `qa_core/cohorts/`, `qa_core/profiles/`, `plugins/_sdk/` (out-of-process plugin SDK and
certification suite), `benchmarks/{dev,validation,heldout}/`, `benchmarks/baselines/`. Everything else as Rev 3.

## 20. Remaining risks

- Local model quality and latency on Deep profile; mitigations: tiers, profiles, benchmarks, provider swap.
- Reference-resolution precision in Tier 1 and the honesty of confidence scores; mitigations: coverage import, runtime
  traces, held-out retrieval eval.
- Kernel complexity in Phase 0 may slip; mitigation: minimal viable kernel (Docker backend, SQLite stores) with
  interfaces fixed, hardening backends later.
- Safety Controller correctness is itself safety-critical; mitigation: its own test suite with fault-injected
  orchestrator crashes before any chaos plugin ships.
- Grok executor interface unknown; mitigation: stub + spec; human and browser-use adapters cover MVP/V1.
- Benchmark goldens require expert time; mitigation: start with reference apps where ground truth is authored with
  the seeded defects.
- 21 weeks is a planning assumption, not a commitment; the MVP gate at Phase 3 is the first real checkpoint.

## 21. Open decisions

1. Product name and license (Apache 2.0 proposed; dependency and model license review in Phase 0).
2. Grok bot integration details (submission API, result/evidence format, auth, cancellation) before Phase 5.
3. Three public repositories for portability checks in Phase 6 (proposal: one Python, one TypeScript, one Tier 2
   language such as Go).
4. Default excluded-test sampling rate for regression selection (proposal 5%).
5. Whether first-party plugins run in-process when signed, or always out-of-process (proposal: in-process allowed
   for signed first-party only).

After approval: freeze architecture, begin Phase 0 by creating the `qa-agents` repository.
