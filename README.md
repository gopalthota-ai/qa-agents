# qa-agents

[![CI](https://github.com/gopalthota-ai/qa-agents/actions/workflows/ci.yml/badge.svg)](https://github.com/gopalthota-ai/qa-agents/actions/workflows/ci.yml)

**Local-first, model-agnostic AI Quality Engineering platform.**

For any software change, qa-agents answers: *what could break, which customers are affected, what must be
validated, what evidence exists, and is it safe to release.* It does this with local models, a persistent
product knowledge graph, a complete quality capability taxonomy, deterministic policy gates and verified
execution evidence.

It is not a test-case generator. It is an evidence-based delivery-assurance system that covers the full
software testing life cycle, reliability engineering and operational readiness, and is designed to be adopted
by any team against their own repositories, frameworks, trackers and environments.

## Status

**All seven phases are implemented.** Phases 0–3 delivered the MVP: secure execution kernel, product intelligence,
quality planning and sandboxed automation (`docs/automation.md`; try `docs/mvp-demo.md`). Phase 4 runs the product itself
in the sandbox (`docs/enterprise-execution.md`). Phase 5 decides releases on that evidence (`docs/governance.md`).
Phase 6 makes it a product (`docs/platform.md`): REST API, web UI, the aiagentgalaxy.ai portal shell, Python SDK, MCP
server, GitHub Action, TestRail/Xray/Zephyr/Confluence/Jira integrations, out-of-process plugins with a certification
suite, a second reference app (TypeScript), portability runs, and release engineering (SBOM, license review, signing).
New here? Start with `docs/getting-started.md`. Install: `docs/install.md`. Hosting: `deployment/README.md`. Open maintainer decisions are listed in `docs/platform.md`.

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
uv sync --extra dev --extra server --extra mcp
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
| `qa_core/orchestration` | LangGraph planning workflows, automation, patch, fix verification, continuous and production workflows |
| `qa_core/governance` | Release assessment, evidence freshness, waivers, replay |
| `qa_core/cohorts`, `qa_core/profiles` | Customer Cohort Intelligence; execution profiles |
| `plugins/` | Testing plugins (pytest, Vitest, Playwright, k6, Toxiproxy chaos, Semgrep, Gitleaks, Trivy, ZAP, Schemathesis, migrations, Promptfoo) and the plugin SDK |
| `execution/` | Failure classifier, repair diff checker, verifier (v2: manual evidence), defect ledger, TestEdit store, manual and browser executors |
| `integrations/` | GitHub PRs and issues, Jira; file tracker by default |
| `apps/cli`, `apps/api`, `apps/mcp` | `qa` command line, REST API, MCP server |
| `web/`, `portal/` | Web UI (React) served at `/agents/qa/`; aiagentgalaxy.ai portal shell |
| `qa_agents_client/` | Python SDK |
| `deployment/` | Container image, compose stack, Caddy, hosting guide |
| `benchmarks/` | Dev, validation and held-out scenario suites and baselines |
| `examples/` | Reference apps (Python, TypeScript), example cohorts, example third-party plugin |

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Contributions are accepted under the
Developer Certificate of Origin; see [CONTRIBUTING.md](CONTRIBUTING.md).
