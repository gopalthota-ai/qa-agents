# Grok executor: integration contract (stub)

The Grok bot is an optional manual-execution adapter. It is not required for MVP or V1; human sessions and the
broker-supervised browser agent cover manual execution. `execution/manual/grok.py` refuses with
`ExecutorNotConfigured` until this contract is agreed and implemented.

## What an external executor must provide

| Concern | Requirement |
|---|---|
| Submission | `POST /runs` with `{case: ManualCase JSON, environment: {id, base_url}, run_id}`; idempotent on `run_id` |
| Authentication | short-lived token scoped to one run, issued by qa-agents; never long-lived credentials |
| Actions | every browser or API action is proposed to qa-agents' action broker (`POST /broker/check`) before it is performed; refused actions are not performed |
| Evidence | per step: status, note, and evidence files (saved page HTML or HTTP transcript, screenshot), uploaded to the run; qa-agents stages them through the kernel's manual runner, where they are hashed, attested and audited |
| Result format | the `steps.json` shape of human sessions: `{case, executor: "grok:<id>", steps: [{index, status, note, evidence: [...]}]}` |
| Cancellation | `POST /runs/{id}/cancel`; the executor stops within 30 s and reports the steps completed |
| Status | `GET /runs/{id}`: `queued`, `running`, `completed`, `cancelled` or `failed` |
| Environments | production only for benign, read-only cases; the approval is checked by qa-agents at submission and at evidence intake |

Verification is the same as for humans. A claimed PASS is VERIFIED only when its evidence shows it, and
CONTRADICTED when the evidence shows otherwise.
