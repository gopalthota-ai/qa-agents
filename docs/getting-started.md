# Getting started with qa-agents

qa-agents reads your requirements and your code, then works out what to test and why. It writes the test strategy and test cases, generates automated tests, runs them in an isolated sandbox and tells you whether the release is ready, with the evidence behind each decision.

You can start at any stage. With only a PRD, you get a requirement review, a test strategy and test cases. Once there is code, it also generates and runs tests.

It runs on your own machine or server. Your code and documents stay with you, and so do the AI models (see [Where the AI runs](#where-the-ai-runs)).

## 1. What you need

| | Needed for | Notes |
|---|---|---|
| macOS or Linux, Python 3.12, [uv](https://docs.astral.sh/uv/), git | everything | |
| Node 20 | the web UI | used once, to build it |
| Docker | running tests | without Docker, everything is planned but nothing runs |
| [Ollama](https://ollama.com) | AI-assisted analysis (optional) | without a model, analysis runs on rules only |

Setup takes about 30 minutes, most of it downloading Docker images the first time.

## 2. Install

```bash
git clone https://github.com/gopalthota-ai/qa-agents && cd qa-agents
uv sync --extra server
(cd web && npm install && npm run build)      # the web UI
uv run qa doctor                              # checks Docker, models and environments
```

Optional, for AI-assisted analysis:

```bash
ollama pull qwen3-coder:30b     # reasoning and test code; needs roughly 20 GB of free memory
ollama pull qwen3:8b            # classifying test failures
```

Without a source checkout, install a release instead; it includes the web UI: `uv tool install "qa-agents[server] @ https://github.com/gopalthota-ai/qa-agents/releases/download/v0.7.0/qa_agents-0.7.0-py3-none-any.whl"`. For the command line only, `uv tool install git+https://github.com/gopalthota-ai/qa-agents` is enough.

## 3. Open the web UI

```bash
QA_LOCAL_ONLY=1 uv run qa serve
```

Open http://127.0.0.1:8080/agents/qa/ and sign in with the admin token printed in the terminal. It's shown only once, so keep it somewhere safe. To create another token later, run `uv run qa api token <workspace> <name> --role admin`.

`QA_LOCAL_ONLY=1` makes sure no AI request leaves your machine.

## 4. Add your product

On **Products → Add a product**, pick how far along you are.

- **Only requirements so far:** for the PRD or specification stage, before there's any code. Name the product, then click **Create and add a PRD**.
- **We have code:** name the product and give the Git repository URL, or a local path if you're self-hosting. qa-agents analyses the code: its endpoints, data, access checks and existing tests. Larger repositories take a few minutes.

Each product opens on **Start here**, which shows what you can do at the stage you're at.

## 5. Analyse a requirement (PRD stage)

Go to **Requirements (PRD) → Analyze a requirement**. Paste the text, or choose a PDF, Word (.docx), Markdown or text file, then click **Analyze requirement**.

You get:

- **Requirement review:** ambiguities, contradictions and missing rules, raised as questions for the product owner. For common domains such as email and payments, it also flags what the PRD leaves out.
- **Business rules:** states and transitions, decisions by plan or role, and rules that must always hold.
- **Test strategy:** which kinds of testing apply, why each one is needed, what risk it covers, and what is deliberately left out.
- **Specialist plans:** performance (with capacity estimates), security, reliability, data integrity, UX and AI quality.
- **Test cases:** each one traced to the requirement it covers.

Share the open questions with the product owner before development starts. That's when they're cheapest to fix.

## 6. Generate and run tests (coding stage)

If you started from a PRD, connect the code first. Use **Start here → Attach the code**, then analyse the PRD again so its test cases map onto the code.

Open an analysis and use **Generate and run tests**:

| Option | What it does |
|---|---|
| Also fuzz the API | sends unexpected inputs to every endpoint and checks the answers against your API spec |
| Also test the running product | runs the API tests a second time over HTTP against the started product, with its real startup, middleware and connections |
| Check the tests catch deliberate defects | makes small deliberate defects in the code behind each requirement and checks a test fails for each (Python only) |
| Use AI models | lets the model write tests no template covers, and repair broken tests |

Tests run in a Docker sandbox, with a throwaway database and outside services replaced by stand-ins. Your environments are never touched.

The run report, under **Test runs**, shows:

- **Results:** every test, with its evidence.
- **Failure causes:** each failure sorted into product defect, suspected defect, contract mismatch, test problem, missing data or environment, with the evidence for that call. Only confirmed test problems are repaired automatically.
- **Requirements coverage:** for each requirement, whether its scenarios were designed, automated, run and verified, and what happened.
- **Coverage audit and mutation score:** what is still unproven, and how many deliberate defects the tests caught.
- **Release decision:** RELEASE, HOLD or BLOCKED, with the reasons.

## 7. Pull requests and releases

- **Code changes → Analyze a change:** compares a branch or commit with its base and shows what could break, which tests to run, which to update and what's missing.
- **Releases → Assess a release candidate:** combines the evidence into a release decision. Evidence that is out of date, or from a different build, doesn't count.
- **Patches:** checks whether a fix can land safely on release branches.
- **Every pull request:** add the GitHub Action, described in [ci/github-actions.md](ci/github-actions.md), to post the quality plan as a comment and run the selected tests.

## Where the AI runs

Wherever you choose. `config/models.yaml` decides it, one AI role at a time:

| Setup | When to use it |
|---|---|
| **Ollama on the same machine** (default) | trying it out, small teams, sensitive code |
| **Your own model server**: vLLM, LM Studio, or any OpenAI-compatible endpoint | teams sharing a GPU server. Set it with `QA_MODEL_<ROLE>=provider/model` |
| **No model** | rules only: strategy, test cases, template tests, execution and release decisions all still work |

qa-agents sends nothing to the project or anyone else. With `QA_LOCAL_ONLY=1`, it refuses any model provider that isn't on your machine.

## Command line

The web UI and the command line do the same things:

```bash
uv run qa product onboard /path/to/repo --product shop        # or: qa product create shop (requirements only)
uv run qa feature analyze shop docs/prd.pdf --out out/        # PRD → review, strategy, test cases
uv run qa change analyze shop --base origin/main --out out/   # a change → impact and test plan
uv run qa automate run shop --package out/<run>.json --mode full --env test-01 --enable service --enable mutation
uv run qa release assess shop --candidate HEAD
```

Add `--no-llm` to run on rules only.

## Getting help

- **Something isn't working:** run `uv run qa doctor`. It checks Docker, models and environments.
- **More detail:** see the [installation guide](install.md), [planning](planning.md), [automation](automation.md) and [governance](governance.md).
- **Bugs and questions:** open an issue at https://github.com/gopalthota-ai/qa-agents/issues.
