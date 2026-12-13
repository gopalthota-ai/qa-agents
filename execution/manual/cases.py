"""Manual test cases: steps a person (or a supervised browser agent) performs, each with what must be observed and, where possible, a
machine-checkable `check` the verifier applies to the step's evidence:

    check: {type: text, value: "Invoice INV-0042"}        evidence (page HTML, text, JSON, HAR) must contain the value
    check: {type: absent_text, value: "globex"}            evidence must not contain it (e.g. another tenant's data)
    check: {type: status, value: 403}                      an HTTP transcript in the evidence shows that status

Steps may also carry `browser` actions so the browser executor can perform them through the action broker."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field

from qa_core.schemas.common import QAModel


class BrowserAction(QAModel):
    kind: Literal["goto", "click", "fill", "select", "expect_text", "screenshot", "wait"]
    target: str = ""          # URL for goto, selector or visible text otherwise
    value: str = ""           # text to type / option / expected text; secrets only as {{secret:NAME}}


class ManualStep(QAModel):
    action: str
    expected: str = ""
    check: dict[str, Any] = Field(default_factory=dict)
    browser: list[BrowserAction] = Field(default_factory=list)


class ManualCase(QAModel):
    id: str
    title: str
    capability_id: str = "manual_exploratory"
    node_ids: list[str] = Field(default_factory=list)
    steps: list[ManualStep]
    environment_id: str | None = None


def load_cases(path: Path) -> list[ManualCase]:
    doc = yaml.safe_load(path.read_text()) or {}
    return [ManualCase.model_validate(c) for c in (doc.get("cases") if isinstance(doc, dict) else doc) or []]


def cases_from_package(pkg, ids: list[str] | None = None) -> list[ManualCase]:
    """Quality-package test cases as manual cases (steps and expectations from the design; checks are added by the tester)."""
    out = []
    for c in pkg.test_cases:
        if ids and c.id not in ids:
            continue
        exp = list(c.expected or [])
        steps = [ManualStep(action=s, expected=exp[i] if i < len(exp) else "") for i, s in enumerate(c.steps or [])]
        if steps:
            out.append(ManualCase(id=c.id, title=c.title, capability_id=c.capability_id, node_ids=list(c.trace.node_ids), steps=steps))
    return out
