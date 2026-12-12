# Contributing

- Architecture is frozen at `docs/plan.md` Revision 4. Propose changes to it before changing boundaries.
- Deterministic tools before LLM calls. New LLM-invoking roles require a plan change.
- Every artifact schema lives in `qa_core/schemas` and is versioned.
- New quality capabilities are YAML entries in `registry/`, not new agents.
- New tools are plugins implementing `plugins/_sdk/protocol.py`.
- `uv run pytest` and `uv run ruff check .` must pass.
