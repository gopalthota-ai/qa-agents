# qa-agents

**Local-first, model-agnostic AI Quality Engineering platform.**

For any software change, qa-agents answers: *what could break, which customers are affected, what must be
validated, what evidence exists, and is it safe to release.* It does this with local models, a persistent
product knowledge graph, a complete quality capability taxonomy, deterministic policy gates and verified
execution evidence.

It is not a test-case generator. It is an evidence-based delivery-assurance system that covers the full
software testing life cycle, reliability engineering and operational readiness, and is designed to be adopted
by any team against their own repositories, frameworks, trackers and environments.

## Status

**Phase 4 complete.** Phases 0–3 delivered the MVP: secure execution kernel, product intelligence
(`docs/intelligence.md`), quality planning (`docs/planning.md`) and sandboxed automation & regression execution
(`docs/automation.md`). Try it: `docs/mvp-demo.md` catches a seeded cross-tenant leak end to end in about ten minutes.
Phase 4 (`docs/enterprise-execution.md`) runs the product itself in the sandbox. It adds k6 against SLOs,
Toxiproxy chaos under the Safety Controller, Semgrep/Gitleaks/Trivy/ZAP, Schemathesis contract fuzzing, migration
round trips, the tenancy/authorization matrix, customer configuration matrices, Promptfoo AI-guardrail evaluation and
the executable patch workflow (`qa patch run`). Phase 5 (delivery governance) is next. See `docs/plan.md` for the
approved architecture and roadmap.

## Principles

1. Works on any repository; depth of analysis is reported per language tier, never hidden.
2. Reuses the frameworks, CI, trackers and environments a team already has.
3. Every opinion is configuration: policies, cohorts, thresholds, taxonomy, model routing, prompts.
4. Every tool is a plugin behind one interface; the core never hardcodes a tool.
5. Deterministic tools before LLM calls. The model ranks, explains and drafts; it never asserts facts the graph can supply.
6. `UNKNOWN` and `NOT_RUN` are first-class. Absence of evidence is never evidence of absence.
7. Nothing executes outside the sandboxed Execution Kernel. Nothing is published without approval.

## Quick start (developer)

```bash
brew install uv ollama && brew services start ollama
ollama pull qwen3-coder:30b
uv sync --extra dev
uv run qa doctor
uv run pytest
```

## Layout

| Path | Purpose |
|---|---|
| `qa_core/schemas` | Versioned Pydantic contracts for every artifact |
| `qa_core/registry` + `registry/` | Quality Capability Registry (taxonomy as YAML) |
| `qa_core/applicability` | Quality Applicability & Risk Engine |
| `qa_core/policy_engine` + `policies/` | Deterministic quality gates |
| `qa_core/model_gateway` + `config/models.yaml` | Provider adapters, capability detection, routing |
| `qa_core/kernel` | Execution Kernel: coordinator, sandbox runner, environments, evidence, manifests, audit |
| `intelligence/` | Product Intelligence Engine (analyzers, knowledge graph, test mapping) |
| `agents/` | The ten LLM-invoking roles, templates and the Auditor |
| `qa_core/orchestration` | LangGraph planning workflows and the quality package renderer |
| `qa_core/cohorts`, `qa_core/profiles` | Customer Cohort Intelligence; execution profiles |
| `plugins/` | Testing plugins (pytest, Vitest, Playwright, k6, Toxiproxy chaos, Semgrep, Gitleaks, Trivy, ZAP, Schemathesis, migrations, Promptfoo) and the plugin SDK |
| `execution/` | Failure classifier, repair diff checker, verifier, defect drafts, TestEdit store; manual executors in Phase 5 |
| `integrations/` | GitHub, GitLab, Jira, Confluence, test management |
| `apps/cli` | `qa` command line |
| `benchmarks/` | Dev, validation and held-out scenario suites and baselines |
| `examples/` | Reference applications used for tutorials and benchmarks |

## License

To be decided (Apache 2.0 proposed).
