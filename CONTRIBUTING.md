# Contributing

- Architecture is frozen at `docs/plan.md` Revision 4. Propose changes to it before changing boundaries.
- Deterministic tools before LLM calls. New LLM-invoking roles require a plan change.
- Every artifact schema lives in `qa_core/schemas` and is versioned.
- New quality capabilities are YAML entries in `registry/`, not new agents.
- New tools are plugins implementing `plugins/_sdk/protocol.py`.
- `uv run pytest` and `uv run ruff check .` must pass. Pull requests run the same checks in CI (`.github/workflows/ci.yml`),
  plus the deterministic benchmarks and the web UI build. To reproduce CI locally without Docker: `QA_DOCKER=off uv run pytest -q`.

## License and sign-off

qa-agents is licensed under the Apache License 2.0. By contributing, you agree that your contribution is licensed
under the same terms.

Every commit must carry a Developer Certificate of Origin sign-off (https://developercertificate.org/), which
certifies that you wrote the change or otherwise have the right to submit it under this license. Add it with:

```
git commit -s
```

This appends a line such as `Signed-off-by: Your Name <you@example.com>` using your git name and email. Pull requests
with unsigned commits are not merged.

Do not submit code copied from sources whose license is incompatible with Apache-2.0, and do not bundle AGPL or GPL
tools (for example k6) into the qa-agents container image; such tools run as separate images pulled at run time.
