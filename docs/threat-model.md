# Threat model (Phase 0)

Scope: the qa-agents platform running on a developer machine or a shared self-hosted server, analysing untrusted
repositories, executing generated or third-party test code, and producing evidence that gates releases.

## Assets
Source code and documents of analysed products · workspace credentials (trackers, environments) · model prompts and
outputs · execution evidence and manifests · runner signing keys · audit log · policy and registry definitions.

## Trust boundaries
1. Model output is untrusted: it never calls a tool directly; the permission broker validates every call.
2. Repository, PR, document and tool content is untrusted data: wrapped and labelled before any prompt.
3. Plugins: first-party signed may run in-process; third-party run out-of-process inside the sandboxed runner.
4. Sandbox: no credentials, read-only source, quotas, default-deny egress.
5. Evidence: only attested manifests from trusted runner identities satisfy gates.

## Threats and controls (enforced in code, tested in `tests/`)
| Threat | Control | Where |
|---|---|---|
| Indirect prompt injection | untrusted wrapping; broker allowlists independent of model text | `model_gateway.wrap_untrusted`, `kernel.permissions` |
| Unauthorized side effects | side-effect tools require approval flag; audit of every check | `kernel.permissions` |
| Dangerous generated code | Docker sandbox: `--cap-drop ALL`, `no-new-privileges`, read-only, quotas, `--network none` | `kernel.runner.DockerRunner` |
| Wrong target / production disruption | environment registry; prod disruptive disabled in code | `kernel.environments` |
| Stale approvals | approvals carry expiry and scope | `schemas.Approval`, `kernel.environments` |
| Fabricated or reused evidence | content hashing, Ed25519 attested manifests bound to build digest; INCOMPATIBLE/STALE/UNTRUSTED classification | `kernel.evidence`, `policy_engine` |
| Tampered audit history | hash-chained append-only log with verification | `kernel.audit` |
| Data exfiltration to model providers | local-only privacy mode refuses non-local providers | `model_gateway.config`, `gateway.provider` |
| Secret leakage | no credentials in sandbox image; job-scoped tokens (Phase 1); ledger redaction (Phase 1) | planned |

## Known gaps in Phase 0 (tracked)
- Egress host allowlisting inside the sandbox is all-or-nothing; a proxy sidecar lands in Phase 3. Jobs needing egress are labelled `egress_enforcement=phase0-bridge-no-host-allowlist`.
- Job-scoped short-lived credentials and secret redaction in the run ledger are Phase 1.
- Plugin package signing and the certification suite are Phase 6; the interface and permission manifest exist now.
- Docker alone is not a complete boundary for hostile code; gVisor/Firecracker backends are optional hardening.
