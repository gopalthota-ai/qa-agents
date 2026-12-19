# Models: sharing and fine-tuning

qa-agents works without any model. With models, it uses the routes in `config/models.yaml`, one per role (reasoning, code, classifier, embedding and others). This page covers two things you can do with the models on your own machine:

1. share them with a hosted qa-agents server, and
2. fine-tune them on qa-agents' own work.

## Share your local models with a hosted server

Ollama has no login, so it stays on `localhost`. `qa models share` sits in front of it and:

- accepts only requests with a valid key (keys are stored hashed in `~/.qa/share-keys.json`),
- forwards only chat, embeddings and model listing, and never pull, push, create, copy or delete,
- forwards only the models you share (by default, the ones `config/models.yaml` routes to),
- limits concurrent requests (2 by default) and refuses the excess with 429,
- logs who called which model and how long it took, never the prompts.

On the machine with the models:

```bash
uv sync --extra server
uv run qa models key create aiagentgalaxy        # shown once
uv run qa models share --host <this machine's Tailscale 100.x address>
```

On the hosted server, in `deployment/.env`:

```bash
QA_SHARED_BASE_URL=http://<that 100.x address>:11500
QA_SHARED_API_KEY=<the key>
QA_MODEL_REASONING=shared/qwen3-coder:30b
QA_MODEL_AUDITOR=shared/qwen3-coder:30b
QA_MODEL_CODE=shared/qwen3-coder:30b
QA_MODEL_CLASSIFIER=shared/qwen3:8b
QA_MODEL_EMBEDDING=shared/qwen3-embedding
```

An override moves a role to another provider or model; the role's other settings (context length, thinking off) stay as configured.

**Connecting the two machines.** Use a private network: [Tailscale](https://tailscale.com) on both machines, with an access rule allowing only the server to reach port 11500. `qa models share` refuses a public address unless you pass `--allow-public`, which is meant only for use behind a TLS tunnel.

**What to expect.**

- The machine must stay on and awake.
- One Apple-silicon Mac serves one or two analyses at a time.
- Requests from every hosted user, including their documents and code, are processed on that machine. Say so in the hosted service's terms.

## Fine-tune the failure classifier

When a test fails and the rules can't tell why, the classifier model gives a second opinion. Its answer can never confirm a cause or create a product defect on its own. Fine-tuning teaches the model from failures whose cause is known.

**1. Collect labels.** The best examples are your own verdicts on real failures:

```bash
uv run qa models label <product> <execution-id> "<test id>" TEST_DEFECT --reason "fixture used a deleted tenant" --by "QA lead"
```

**2. Build the training data.** This writes train, valid and test splits in chat format. Each example is the exact prompt the classifier sends at run time, plus the right answer. A case's split is fixed by a hash of its id, so the test split is never trained on.

```bash
uv run qa models training-data --include-runs     # your labels + benchmarks/*/failures + evidence-confirmed run results
```

**3. Measure the current model,** so there is something to beat:

```bash
uv run qa models eval-classifier --model local-ollama/qwen3:8b
```

**4. Train a LoRA adapter** with MLX. This needs an Apple-silicon Mac. The first run downloads the base model, `mlx-community/Qwen3-8B-4bit` (4.6 GB, Apache-2.0).

```bash
uv sync --extra train
uv run --extra train qa models train
```

**5. Serve it and compare.** Keep the fine-tuned model only if it scores higher than the model it would replace:

```bash
uv run --extra train qa models serve-trained                  # http://127.0.0.1:8081/v1, provider local-mlx
uv run qa models eval-classifier --model local-mlx/mlx-community/Qwen3-8B-4bit
```

**6. Use it.** Set `QA_MODEL_CLASSIFIER=local-mlx/mlx-community/Qwen3-8B-4bit` while `serve-trained` is running.

**How much data.** Under about 200 labelled failures, expect little or no gain, and a test split too small to show a real difference. The labelled dataset in this repository has 56 cases (42 train, 5 valid, 9 test).

Baseline on those 9 test cases:

| Model | Accuracy |
|---|---|
| `qwen3:8b` | 0.44 |
| `qwen3-coder:30b` | 0.67 |
