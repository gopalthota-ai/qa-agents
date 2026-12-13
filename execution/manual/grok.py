"""Grok bot executor: optional adapter stub (the user decided it is not required for MVP/V1). The integration contract is specified in
docs/executors/grok.md; until a submission API, result format, authentication and cancellation are agreed, the adapter refuses clearly
instead of guessing."""
from __future__ import annotations


class ExecutorNotConfigured(RuntimeError):
    pass


class GrokExecutor:
    kind = "grok"

    def __init__(self, config: dict | None = None):
        self.config = config or {}

    def run(self, *_a, **_k):
        raise ExecutorNotConfigured("the Grok executor is a stub: see docs/executors/grok.md for the integration contract it must implement")
