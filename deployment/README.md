# Hosting on aiagentgalaxy.ai

The portal at `https://aiagentgalaxy.ai/` lists agents from `portal/agents.json`. The QA agent is the first one:

- web UI at `/agents/qa/`
- API at `/api/v1`, with docs at `/api/docs`

Adding an agent means adding a service, a Caddy route and a manifest entry. The portal itself does not change.

These files prepare the deployment. Nothing here has been deployed. Choosing a host, pointing DNS and creating
the first tokens are operator steps.

## 1. A host

One Linux VM with a public IPv4, Docker and the compose plugin:

| Mode | Size |
|---|---|
| Planning only | 2 vCPU / 4 GB |
| Sandboxed execution or local models | 8+ vCPU / 32 GB; a GPU or Apple-silicon box for local Qwen models |

## 2. DNS at GoDaddy

In the GoDaddy DNS manager for `aiagentgalaxy.ai`
(https://dcc.godaddy.com/control/portfolio/aiagentgalaxy.ai/), go to DNS and then Manage DNS:

| Type | Name | Value | TTL |
|---|---|---|---|
| A | `@` | the VM's public IPv4 | 600 |
| CNAME | `www` | `@` | 1 hour |

Remove any parked or forwarding records for `@` that GoDaddy created, and wait until `dig +short
aiagentgalaxy.ai` returns the VM's address. Caddy then obtains TLS certificates on its own, which needs
ports 80 and 443 open.

## 3. Start

```bash
git clone <this repository> qa-agents && cd qa-agents/deployment
cp .env.example .env            # set QA_SHARED_BASE_URL / QA_SHARED_API_KEY if the platform's models run elsewhere
docker compose up -d --build
docker compose exec qa qa api token acme admin-name --role admin --root /data
```

The command prints the token once. Users sign in at `https://aiagentgalaxy.ai/agents/qa/` with it.
Each token belongs to one workspace, and workspaces never see each other's products, jobs, evidence,
waivers or defects.

## 4. Models

Initially, LLM requests go to the platform's own endpoint (`QA_SHARED_BASE_URL`, OpenAI-compatible: Ollama,
vLLM or LM Studio). Workspaces can map roles to their own models through workspace overrides; see
`config/models.yaml`. Running `docker compose --profile models up -d` adds an Ollama service on the same
host.

## 5. Execution on a shared host

The container starts with `QA_API_EXECUTION=disabled`. In that mode a workspace can still:

- onboard repositories and analyze changes and PRs;
- plan tests across the taxonomy;
- assess releases on evidence uploaded from its own CI and replay those decisions;
- manage waivers and defects.

Running other people's code (automation, patch and fix verification) on a public server needs an isolating
sandbox runtime. Enable it only on a dedicated execution host where Docker uses gVisor (`runsc`) as its
runtime and egress goes through the kernel's allowlisting proxy. Teams that self-host can enable execution
on their own machines.

## 6. Operate

- Back up the `qa-data` volume: workspaces, tokens and evidence.
- Upgrade with `git pull && docker compose up -d --build`.
- Health: `curl https://aiagentgalaxy.ai/api/v1/health`.
- Every write is in each workspace's audit log (`kernel/audit.sqlite`).
