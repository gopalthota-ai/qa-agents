# The open-source product (Phase 6)

qa-agents runs four ways:

- a CLI on a laptop;
- a self-hosted server with a web UI;
- a CI step;
- a workflow inside the aiagentgalaxy.ai agent portal.

All four use the same core, the same evidence and the same decisions.

## Surfaces

| Surface | What | Where |
|---|---|---|
| CLI | everything, including execution | `qa --help` |
| REST API | products, changes, packages, automation, executions, releases (assess and replay), waivers, defects (triage and fix verification), patches, jobs, benchmarks, settings | `qa serve`; OpenAPI at `/api/docs` |
| Web UI | the API's workflows: onboarding, change dashboard and quality package, applicability matrix, test design, executions with verifier verdicts, release decisions with evidence freshness and replay, defects, patches, waivers, jobs, benchmarks, settings | `/agents/qa/` |
| Portal | agent gallery for aiagentgalaxy.ai, driven by `portal/agents.json` | `/` with `QA_PORTAL=1` |
| Python SDK | `qa_agents_client.QAClient`: waits for background jobs | `pip install qa-agents` |
| MCP server | `list_products`, `analyze_change`, `assess_release`, `list_defects`, `capability` for MCP clients (planning and governance, not execution) | `python -m apps.mcp.server` |
| CI | `qa ci run` and the composite GitHub Action | `docs/ci/github-actions.md` |
| Integrations | GitHub PR comments and issues; Jira; TestRail, Xray, Zephyr Scale (cases and results); Confluence (packages as pages) | `qa export ...`, `qa defect file` |

## Server security model

- **Tokens.** Every API request carries a bearer token bound to one workspace. Tokens are stored as SHA-256
  hashes. Workspaces never see each other's products, jobs, evidence, waivers or defects; `tests/test_api.py`
  checks this.
- **Roles.** `admin`, `member` and `viewer`. Viewers cannot write. Waivers are approved in the caller's name
  only, unless the caller is an admin. A defect becomes *verified* only through fix verification, never
  through the API.
- **Onboarding.** By `repo_url` (https, allowlisted hosts, no credentials in the URL) or, on self-hosted
  servers, by local path (`QA_API_ALLOW_LOCAL_PATHS=1`).
- **Execution.** `QA_API_EXECUTION=disabled` turns off everything that runs repository code: automation, patch
  and fix verification. Hosted multi-tenant deployments use it unless the execution host runs an isolating
  container runtime; see `deployment/README.md`.

## Plugins

First-party plugins run in-process. Third-party plugins run **out of process**, speaking JSON-RPC over stdio.
The host validates everything they return against their permission manifest: container image only, safety
class, egress hosts, no source override, no undeclared secrets. A plugin must pass `qa plugins certify` before
a workspace trusts it. See `docs/plugin-guide.md`.

## Portability and held-out results

| Run | Result | Report |
|---|---|---|
| Three public repositories (Python, TypeScript, Go) | onboarding and latest-change analysis per language tier | `benchmarks/baselines/portability.md` |
| Held-out split, first run | critical impact recall 0.6: two misses | `benchmarks/baselines/heldout-scenarios-first-run.md` |
| Held-out split, after the fix | 1.0, no longer held out | `benchmarks/baselines/heldout-scenarios-post-fix.md` |

The held-out split is five scenarios on the second reference app (`examples/ref-app-ts`). On the first run,
both misses traced to one generic TypeScript resolver bug: relative imports through `../` were not normalized.
It is fixed, and the post-fix run is labelled as such.

On the public repositories:

- the FastAPI template and the Express realworld app are Tier 1, with endpoints, tables and test-to-endpoint
  mapping;
- the Go repository is Tier 2, with no endpoints, so the change workflow stays conservative and marks 91
  capabilities UNKNOWN rather than NOT_APPLICABLE.

## Release engineering

```bash
scripts/release.sh   # wheel + sdist, web UI, container image, CycloneDX SBOM, license review, SHA256SUMS, signature when a key is set
```

The wheel ships the registry, policies, configuration, example cohorts, portal and baselines under
`qa_agents_data/` (`qa_core/paths.py`). An installed `qa` works outside a checkout. Signing uses the
maintainer's own minisign or cosign key; the script never creates keys.

## Still open (decisions for the maintainer)

- **License.** Apache-2.0 was proposed in the plan. No LICENSE file is committed until it is decided.
  `scripts/sbom.py` writes a dependency license review: 188 components, of which 2 are MPL-2.0 and need a
  conscious decision (`certifi`, and one transitive package with a dual expression).
- **Name and public repository.** The GitHub Action defaults to installing from `gopalthota-ai/qa-agents`,
  which must exist and be public before external users can use the action.
- **Hosting.** The deployment for aiagentgalaxy.ai is prepared, not performed. Choosing a host and pointing
  DNS are operator steps; see `deployment/README.md`.
