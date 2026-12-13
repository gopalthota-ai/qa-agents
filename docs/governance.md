# Delivery governance (Phase 5)

Phase 5 turns execution evidence into release decisions that can be trusted, audited and replayed. It also closes
the loop after a release: defects through to verified fixes, manual and browser execution, read-only production
checks, and a continuous workflow.

## Release assessment

```bash
qa release assess <product> --candidate v1.4.0 [--since v1.3.0] [--pack release --pack regulated]
qa release replay <product> <release-id>
```

1. **What shipped.** The change workflow runs on `since..candidate`. It produces applicability for the whole
   delta and the regression selection that must be fresh. Without `--since`, the delta starts at the last
   RELEASE record, then the last tag, then the parent commit.
2. **What the evidence is worth for this build.** Every stored result of the product is judged for the
   candidate:

   | Freshness | When |
   |---|---|
   | FRESH (same build) | produced on the candidate |
   | FRESH (carried forward) | produced on an ancestor, and nothing changed since touches its graph scope, or only non-code files changed |
   | STALE | the impact of `built..candidate` reaches its scope, its scope is unknown, or it is a product-wide check (scans, performance, chaos, contracts, AI, migrations, probes, smoke) and code changed |
   | INCOMPATIBLE | produced on a build that is not an ancestor of the candidate |
   | UNTRUSTED | no manifest, or the attestation does not verify with the workspace runner key |

   Per test, the newest usable result is used. Every selected regression test needs a FRESH result: unrelated
   fresh passes cannot replace a stale impacted test.
3. **Gates.** The base gates plus the product's policy packs are evaluated with active waivers and the open
   defect ledger. The decision is RELEASE, HOLD or BLOCKED, and it is never written by a model.
4. **Record and replay.** The release record stores everything the decision used: the evidence rows with their
   freshness, waivers, open defects, the matrix, the policy version and a digest. `replay` re-evaluates it as of
   the original instant. It fails when evidence was removed, the policy changed, or any gate differs.

## Policy library

| Pack | Adds |
|---|---|
| (base) | smoke, regression, tenant isolation, migration, performance SLO, security scan, chaos recovery, AI safety, observability |
| `release` | no open S1 defect (not waivable); at most two open S2 defects |
| `regulated` | secrets clean and migration rollback proven (not waivable); DAST on API change; regression evidence ≤ 72h |
| `production` | read-only post-deployment probes within 24h |

```bash
qa policy-packs
qa product config <product> policy_packs '["release", "regulated"]'
```

## Waivers

```bash
qa waiver grant regression_mandatory dana "verified manually in staging; tests follow in #812" --approved-by lee --expires-in 2d --product shop
qa waiver list --product shop
qa waiver revoke <id> --by lee
```

A grant is refused in each of these cases:

- the gate is not waivable;
- there is no expiry, the expiry is in the past, or it is beyond 30 days;
- the approver is the owner;
- the reason is too thin to say what risk is accepted.

Waivers can be scoped to a product and to a candidate build. Every grant, refusal and revocation is in the
audit log.

## Defects

```bash
qa defect list --product shop
qa defect approve <id> --by lee
qa defect file <id> --by lee                         # tracker from product config: file (default) | github | jira
qa defect verify <id> <fix-commit> --by lee          # sandbox
```

Defects are drafted from execution runs and deduplicated across runs. A recurrence becomes an occurrence, not a
new defect. Each defect keeps a reproduction recipe: the plugin, the generated files that held the failing
checks, and the existing tests to select. **Fix verification** checks out the fix in a worktree. It re-runs
exactly those checks there, then the fix's regression selection, all in the sandbox. The defect is
**verified** only when the reproduction passes with VERIFIED evidence bound to the fix commit and regression is
green. Otherwise it is **reopened**. Both reports stay in the product's evidence, so the release workflow can
use them.

Lifecycle: draft → approved | rejected → filed → fix_proposed → verified | reopened → closed. Any other
transition is refused. Jira credentials come only from `JIRA_URL`, `JIRA_USER` and `JIRA_TOKEN`.

## Manual and browser execution

```bash
qa manual start shop cases.yaml TC-INV-1 dana --env test-01
qa manual record <session> 2 PASS --evidence invoices.html --evidence invoices.png --note "INV-0042 listed"
qa manual complete <session> [--vision]
qa manual browser shop cases.yaml TC-WEB-1 --env test-01 --secret QA_PASSWORD=SHOP_TEST_PASSWORD [--llm]
```

- **Human sessions.** The environment authorizes the session at start and again when the evidence is
  submitted, so production needs an unexpired approval both times. Evidence files go through the kernel's
  manual runner and are hashed, attested and audited like sandbox output.
- **Verifier v2.** Each step's claim is judged from its own evidence, using `check: {type: text | absent_text
  | status, value}` against saved pages, text or HTTP transcripts. A PASS whose page shows something else is
  CONTRADICTED. A screenshot-only claim is UNVERIFIED unless a vision model judged it (`--vision`, role
  `vision`). That judgement is stored as evidence, so verification stays a function of the evidence.
- **Browser agent.** Actions are scripted in the case, or proposed by a model from the step text, which is
  passed as untrusted input. The **action broker** vets each one outside the agent:
  - only the environment's hosts, over http(s);
  - credentials only as `{{secret:NAME}}` references, never literals, and none in production;
  - no committing or destructive clicks in production;
  - an action budget, with every decision audited.

  Approved actions run in Playwright inside the sandbox. Egress goes only through the allowlisting proxy, and
  the runner repeats the host check. Secrets travel as job environment variables, never in the action list or
  the evidence.
- **Grok.** An optional stub that refuses clearly until its contract is agreed; see
  `docs/executors/grok.md`.

## Egress allowlisting

A job that may reach the outside runs on a job-private internal network. Its only route out is a proxy container
that is also attached to the upstream network. The proxy:

- forwards HTTP and tunnels HTTPS only to the job's effective allowlist, which is the job's request
  intersected with the environment's `allowed_hosts`;
- answers 403 to everything else;
- logs every decision to `egress.log`, which becomes job evidence.

A tool that ignores proxy settings has no network at all.

## Production verification

```bash
qa verify production shop prod --approved-by sre-oncall --build v1.4.0
```

The probes are GET and HEAD only, refused otherwise at generation, at validation and in the probe script. Their
targets come from `production.probes` or from the graph's unauthenticated GET endpoints. They also include an
identity probe: the environment must report the build under assessment
(`production.identity: {path: /version, field: build}`). Production jobs are benign-only, a code-level guard,
and always need an approval. Results feed the `production` pack's `post_deploy_verification` gate.

## Continuous workflow

```bash
qa continuous run shop [--full-suite]
```

The workflow runs these steps:

1. It refreshes the graph.
2. It finds flaky tests: a test that both passed and failed on the same build gets a QUARANTINE proposal. The
   owner is the last author of the test, with a 14-day expiry. A proposal never drops a test from a gate.
3. With `--full-suite`, it calibrates selection: the latest change's selection runs against the full suite on
   the same build, and failures outside the selection are misses.
4. It lists escaped defects.
5. When the miss rate is over 5%, it raises the product's excluded-test sample rate. The change workflow
   reads that rate from `regression.sample_rate`. The sample is seeded by the change's content, so the same
   change always samples the same tests and release assessments are repeatable.

## Verified (dev, Docker on macOS)

| Check | Result |
|---|---|
| `qa bench release`: known-blocking situations | 9/9 held, **0 false release approvals** |
| `qa bench release`: positive controls | 3/3 released |
| `qa bench release`: replay | 12/12 reproduced |
| Fix verification (s006 cross-tenant export leak) | non-fix REOPENED, real fix VERIFIED |
| Planted false manual pass | CONTRADICTED |
| Manual cases with step evidence | 3 cases attested and verified |
| Browser agent | allowed steps VERIFIED; injected off-environment step refused; host absent from the proxy log; secret absent from evidence |
| Egress proxy | allowlisted host reached; other host 403; direct connection impossible |
| Production probes | identity mismatch fails; write probes refused; disruptive job in prod REJECTED |

Tests: `tests/test_governance.py`, `test_manual_executors.py`, `test_continuous.py`, `test_trackers.py`
(no Docker). Docker-backed: `test_egress_probe_docker.py`, `test_fix_verification_docker.py`,
`test_browser_executor_docker.py`.

## Not in Phase 5

- **Interactive browser-use loop.** A model observing the live DOM between actions is not built. The broker's
  per-action `check` is the interface such a loop plugs into, and today's model path proposes a plan
  up front.
- **Vision verification.** It needs the `vision` role served, for example `qwen3-vl`, which is not pulled on
  the dev host. Without it, screenshot-only steps stay UNVERIFIED by design.
- **Quarantine application.** Quarantine is proposed with an owner and expiry. Applying it is a reviewed
  configuration change, not automatic.
