"""Verifier v2 for manual and browser evidence: a step's claimed outcome is checked against what its evidence shows. A PASS whose page
does not contain the expected text is CONTRADICTED; a step with only a screenshot is UNVERIFIED unless a vision model judged it (that
judgement is itself stored as evidence, `vision-step-<n>.json`, so verification stays a pure function of the evidence)."""
from __future__ import annotations

import json
import re
from typing import Any

TEXTUAL = (".html", ".htm", ".txt", ".json", ".har", ".log", ".md", ".csv", ".xml")


def _texts(names: list[str], files: dict[str, bytes]) -> list[str]:
    return [files[n].decode(errors="replace") for n in names if n in files and n.lower().endswith(TEXTUAL)]


def step_outcome(step: dict[str, Any], files: dict[str, bytes]) -> str | None:
    """'passed' | 'failed' from the evidence alone, or None when the evidence cannot decide."""
    names = list(step.get("evidence") or [])
    check = step.get("check") or {}
    texts = _texts(names, files)
    kind, value = check.get("type"), check.get("value")
    if kind == "text" and texts:
        return "passed" if any(str(value).lower() in t.lower() for t in texts) else "failed"
    if kind == "absent_text" and texts:
        return "failed" if any(str(value).lower() in t.lower() for t in texts) else "passed"
    if kind == "status" and texts:
        seen = {int(m) for t in texts for m in re.findall(r'"status"\s*:\s*(\d{3})', t)} | {int(m) for t in texts for m in re.findall(r"HTTP/[\d.]+ (\d{3})", t)}
        if seen:
            return "passed" if int(value) in seen else "failed"
    vision = files.get(f"vision-step-{step.get('index')}.json")
    if vision:
        try:
            v = json.loads(vision)
            if v.get("supports") is True:
                return "passed"
            if v.get("supports") is False:
                return "failed"
        except ValueError:
            return None
    return None


def entries_from_steps(raw: bytes, files: dict[str, bytes]) -> dict[str, str]:
    doc = json.loads(raw or b"{}")
    case = doc.get("case", "case")
    out: dict[str, str] = {}
    outcomes = []
    for st in doc.get("steps") or []:
        if st.get("status") not in ("PASS", "FAIL"):
            continue
        o = step_outcome(st, files)
        outcomes.append(o)
        if o:
            out[f"manual:{case}::step-{st.get('index')}"] = o
    if outcomes and all(o is not None for o in outcomes):
        out[f"manual:{case}"] = "passed" if all(o == "passed" for o in outcomes) else "failed"
    elif any(o == "failed" for o in outcomes):
        out[f"manual:{case}"] = "failed"
    return out
