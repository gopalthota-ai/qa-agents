# Install on a fresh machine

The target is under 30 minutes. Most of the time goes to pulling the sandbox images, which happens once.

## Prerequisites

macOS or Linux, with git, Python 3.12 and [uv](https://docs.astral.sh/uv/). Add Docker for sandboxed
execution; without Docker everything plans, and nothing executes (NOT_RUN). Add Node 20 to build the web
UI, and Ollama for local models.

## Install as a tool (users)

```bash
uv tool install git+https://github.com/gopalthota-ai/qa-agents          # CLI, analyzers (Python, TypeScript), planning, execution
uv tool install "qa-agents[server] @ git+https://github.com/gopalthota-ai/qa-agents"   # also `qa serve` (REST API + web UI)
qa doctor
```

The web UI files are not in the Python package: `qa serve` from a source checkout (below) or the container image in
`deployment/` serves them.

## Steps (from source)

```bash
git clone https://github.com/gopalthota-ai/qa-agents && cd qa-agents
uv sync --extra dev --extra server                        # ~1 min
uv run qa doctor                                          # checks Docker sharing, models, environments
(cd web && npm install && npm run build)                  # ~1 min, optional (web UI)
ollama pull qwen3-coder:30b                               # optional; planning works without models (deterministic profile)
```

## First product

```bash
uv run qa product onboard /path/to/your/repo --product shop
uv run qa change analyze shop --base origin/main --profile quick --no-llm
uv run qa automate run shop --package .qa/products/shop/packages/<run>.json --env test-01   # Docker
uv run qa release assess shop --candidate HEAD
uv run qa serve      # http://127.0.0.1:8080/agents/qa/ (the admin token is printed once)
```

## Verify the installation

```bash
uv run pytest -q                 # Docker tests skip without a daemon
uv run qa bench scenarios        # planning benchmark, ~1 min
uv run qa bench release          # release governance benchmark, ~15 s
```
