# Quality planning (Phase 2)

Change-driven, feature-driven and patch-driven workflows turn a diff or a requirement document into a traceable
quality package: impact, risk, customer cohorts, an applicability decision for every one of the 165 capabilities,
strategy, functional test cases, domain plans, regression decisions, a gate preview and an auditor verdict.
Nothing in this phase executes tests; every output is a plan with evidence references.

## Pipeline

```
ChangeSet (git diff + base/head snapshots)            feature doc -> requirements -> retrieval -> seeds
        │
impact (graph) -> risk (weighted factors) -> cohorts (pairwise matrix) -> context digest
        │
applicability engine (rules, signal strength, fallback table, org pins, AI escalation-only)
        │
strategy (template, T3 enrich) -> functional cases (template, T3) -> domain plans (template, T3) -> coverage backlog
        │
regression decisions (KEEP/RUN/UPDATE/ADD/REVIEW/EXPAND + 5% sampled excluded) -> auditor (T5) -> gate preview -> package 00–24
```

LangGraph orchestrates the nodes (`qa_core/orchestration/change_workflow.py`); the execution profile
(`config/profiles.yaml`) decides which tiers may call a model, and the budget stops calls when exhausted.
Without a reachable provider (or with `--no-llm`) the same pipeline runs on deterministic tiers only.

## ChangeSet extraction

`intelligence/changes.py` indexes the base ref in a temporary read-only worktree and the head (ref or working
tree) incrementally, then maps hunks to graph nodes:

- symbols by span overlap; endpoints through their handler (`ROUTES_TO`); migrations by file; flags by comparing
  the removed and added definition text per flag, so flipping one default seeds only that flag;
- module-level variables are symbols (`kind: variable`) and function bodies that read them carry `CALLS` edges, so
  a changed constant, cache or config object impacts its readers; parameter type annotations carry `CALLS` edges to
  the model class, so a schema field change reaches the endpoints that accept it;
- dependency changes (pyproject/package.json/lockfiles), contract changes (added/removed endpoints, response-model
  or field changes, auth changes with their consumers) and change kinds (code, test, docs, config, schema,
  dependency, build, infra, ci, ui, auth, cache, background_job, observability, tenant_boundary, sensitive_data,
  api_contract, feature_flag, patch, backport) are derived from paths, nodes and the changed text.

A snapshot taken on a dirty working tree is never reused as the base for its own commit.

## Applicability engine

Every capability gets a decision with evidence refs, rule ids, risk justification, prerequisites, confidence and
what would resolve an UNKNOWN. Rules (`policies/applicability.yaml`):

| situation | result |
|---|---|
| registry signal matched by evidence from the changed symbols themselves (seeds, their direct edges, change kinds, contract/dependency changes) | priority default: P0 MANDATORY, P1 RECOMMENDED, P2 CONDITIONAL |
| signal matched only by nodes reached transitively | one level lower (`strength:weak_transitive_evidence`); tenant capabilities never downgrade |
| performance / chaos / production signals on plain Endpoint or Table evidence | strong only when the change kind is cache, job, schema, dependency, infra, config, added endpoint |
| no signal matched, dependency resolution ≥ 0.8, fresh snapshot, no Tier 2 code in region | NOT_APPLICABLE with evidence of absence |
| no signal matched otherwise | UNKNOWN with the blocker named |
| signal vocabulary unobservable (SLO, Runbook, Incident, Alert, BusinessRule, Release, Workflow) | UNKNOWN until the product profile declares them |
| capability without registry signals | domain fallback: functional → RECOMMENDED on code change; security → CONDITIONAL on auth/sensitive/tenancy/contract/dependency changes; data → CONDITIONAL when tables are in the region; others → CONDITIONAL only for infra/config/dependency/build/schema/job changes, else NOT_APPLICABLE |
| docs-only change | NOT_APPLICABLE for everything observable |
| org pins | regression, SAST, secrets scanning MANDATORY on every change |
| HIGH/CRITICAL risk on a product change | baseline MANDATORY: regression, api, integration, unit, tenant_isolation, authorization |
| conflicting evidence (co-change only) | RECOMMENDED + `escalate_for_review` |
| Change & Impact agent proposes a change | applied only upward and only with node ids that exist in the graph; downward proposals are recorded as notes |

## Customer cohorts

`examples/cohorts/cohorts.example.yaml` shows the 12-dimension `CustomerCohort`. Affected cohorts are those whose
flags, deployment, versions, regions, SSO or customization intersect the impact; the representative configuration
matrix is pairwise over the relevant dimensions, weighted by criticality. Without a cohort file the engine assumes
one "all customers" cohort and says so in the assumptions.

## Regression decisions

For every existing test: `KEEP | RUN | UPDATE | ADD | REVIEW | QUARANTINE | DEPRECATE | EXPAND | REBASELINE`.
Selection = baseline suites (profile) ∪ impacted tests ∪ history (tests of files that co-changed) ∪ expansion when
resolution confidence is low or a tenant boundary changed ∪ a 5 % sample of excluded tests (false-negative
measurement). Untested impacted endpoints become `ADD` proposals; contract changes mark their tests `REVIEW`;
deleted targets mark tests `UPDATE`.

## Auditor

Deterministic first: grounding rate of cited node ids, every MANDATORY capability has a case or plan item, every
testable requirement has a case, every case has an expected result, injection patterns in untrusted input →
REJECT. The Auditor model is invoked only when the profile says so (`high_risk`, `recommendation`, `always`).

## Commands

```
qa change analyze <product> --base origin/main [--head <ref>] [--profile quick|standard|deep] [--no-llm] [--out dir]
qa change analyze <product> --pr 123 [--publish]            # checks out the PR, comments the package (marker-updated)
qa change analyze <product> --base v2.3 --patch-version 2.x --patch-version 3.x   # patch workflow
qa feature analyze <product> docs/prd.md                      # feature-driven (Markdown/PDF)
qa bench scenarios [--profile quick] [--only s006] [--keep out/] # replay benchmarks/dev/scenarios and score
```

## Acceptance (dev split, 30 scenarios, quick profile, no model)

| metric | threshold (Alpha) | result |
|---|---|---|
| critical impact recall | ≥ 90 % | 1.0 |
| impact precision (complete cases) | ≥ 70 % | 1.0 |
| critical mandatory-testing recall | ≥ 95 % | 1.0 |
| unsupported NOT_APPLICABLE (safety-critical) | 0 | 0 |
| grounding | ≥ 99 % | 1.0 |
| requirement coverage | ≥ 90 % | 1.0 |
| every capability decided | yes | yes |
| latency per scenario | recorded | ~0.4 s (deterministic tiers) |

Report: `benchmarks/baselines/dev-scenarios-quick.md`. Standard/deep profiles add model calls; their latency and
quality are recorded per run in section 22 of the package. The goldens were authored alongside the seeded defects;
the validation and held-out splits are still empty and will be populated with the second reference app and public
repositories.

Known limits: cohort data must be supplied; signal-less capabilities rely on domain fallbacks; TS contract
changes are detected through Python response models only; the feature workflow maps requirements lexically.
