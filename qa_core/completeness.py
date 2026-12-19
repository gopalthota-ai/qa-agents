"""Requirement completeness review: what the PRD forgot to say.

Domain packs (`qa_core/domain_packs/*.yaml`; a workspace may add its own) hold rules of the form "when a requirement talks about X and
the document never mentions Y, raise Z". The `core` pack applies to every product; other packs apply when the document matches enough
of their keywords. Each finding is labelled DERIVED, RECOMMENDED, QUESTION, OBLIGATION, ASSUMPTION or CONTRADICTION, so the agent never
presents general knowledge as the product's requirement. Deterministic.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from qa_core.schemas.planning import CompletenessItem, CompletenessReview, Requirement

PACK_DIR = Path(__file__).parent / "domain_packs"
ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
KIND_ORDER = {"CONTRADICTION": 0, "OBLIGATION": 1, "DERIVED": 2, "QUESTION": 3, "RECOMMENDED": 4, "ASSUMPTION": 5}


@lru_cache(maxsize=8)
def load_packs(extra_dir: str | None = None) -> tuple[dict[str, Any], ...]:
    dirs = [PACK_DIR, *([Path(extra_dir)] if extra_dir else [])]
    packs = []
    for d in dirs:
        for f in sorted(d.glob("*.yaml")):
            doc = yaml.safe_load(f.read_text()) or {}
            if doc.get("id"):
                packs.append(doc)
    return tuple(packs)


def detect_domains(text: str, packs: tuple[dict[str, Any], ...]) -> list[str]:
    out = []
    for p in packs:
        det = p.get("detect") or {}
        if det.get("always"):
            out.append(p["id"])
            continue
        hits = sum(1 for k in det.get("keywords", []) if re.search(k, text, re.IGNORECASE))
        if hits >= int(det.get("min_hits", 2)):
            out.append(p["id"])
    return out


def _attribute(reqs: list[Requirement], when: list[str], keep: int = 3) -> list[str]:
    """The requirements a finding is about: those that use the most distinct trigger words (a requirement that says "unsubscribe" and
    "campaign" beats one that only says "campaign"), at most `keep`."""
    scored = []
    for r in reqs:
        words = {m.group(0).lower() for w in when for m in re.finditer(w, r.text, re.IGNORECASE)}
        if words:
            scored.append((len(words), r.id))
    if not scored:
        return []
    best = max(n for n, _ in scored)
    return [rid for n, rid in scored if n == best][:keep]


def _contradictions(reqs: list[Requirement]) -> list[CompletenessItem]:
    """Two requirements that give different numeric limits for the same thing ("at most 5 projects" vs "at most 10 projects")."""
    limits: dict[str, list[tuple[str, int]]] = {}
    for r in reqs:
        for m in re.finditer(r"\b(?:at most|up to|no more than|maximum of)\s+([\d,]+)\s+([a-z]+)", r.text, re.IGNORECASE):
            limits.setdefault(m.group(2).lower().rstrip("s"), []).append((r.id, int(m.group(1).replace(",", ""))))
    out = []
    for noun, vals in limits.items():
        distinct = {v for _, v in vals}
        ids = sorted({rid for rid, _ in vals})
        if len(distinct) > 1 and len(ids) > 1:
            out.append(CompletenessItem(id=f"contradiction-{noun}", kind="CONTRADICTION", category="consistency", severity="high", requirement_ids=ids,
                                        source="core:numeric-limits",
                                        text=f"Different limits for {noun}s: " + ", ".join(f"{rid} says {v}" for rid, v in vals) + ". Which applies, and when?",
                                        why="Two limits for the same thing cannot both be tested as correct."))
    return out


def review_completeness(reqs: list[Requirement], text: str, extra_dir: str | None = None) -> CompletenessReview:
    packs = load_packs(extra_dir)
    domains = detect_domains(text, packs)
    items: dict[str, CompletenessItem] = {}
    testable = [r for r in reqs if r.testable is not False] or reqs
    for p in packs:
        if p["id"] not in domains:
            continue
        for rule in p.get("rules", []):
            if any(re.search(u, text, re.IGNORECASE) for u in rule.get("unless", [])):
                continue                                   # the PRD already addresses it
            ids = _attribute(testable, rule.get("when", []))
            if not ids:
                continue
            items[rule["id"]] = CompletenessItem(
                id=rule["id"], kind=rule["kind"], category=rule.get("category", "general"), severity=rule.get("severity", "medium"),
                text=rule["text"], why=rule.get("why", ""), requirement_ids=ids, source=f"{p['id']}:{rule['id']}",
                scenarios=list(rule.get("scenarios", [])), oracles=list(rule.get("oracles", [])), references=list(rule.get("references", [])))
    found = [*_contradictions(testable), *items.values()]
    found.sort(key=lambda i: (KIND_ORDER.get(i.kind, 9), ORDER.get(i.severity, 9), i.id))
    counts: dict[str, int] = {}
    for i in found:
        counts[i.kind] = counts.get(i.kind, 0) + 1
    words = {"CONTRADICTION": "contradiction", "OBLIGATION": "possible obligation", "DERIVED": "derived requirement", "QUESTION": "open question",
             "RECOMMENDED": "recommendation", "ASSUMPTION": "assumption"}
    parts = [f"{n} {words[k]}{'s' if n != 1 else ''}" for k, n in sorted(counts.items(), key=lambda kv: KIND_ORDER[kv[0]])]
    critical = sum(i.severity == "critical" for i in found)
    summary = (f"Reviewed against {', '.join(domains)} knowledge: " + (", ".join(parts) if parts else "nothing missing found") +
               (f"; {critical} critical" if critical else "") + ".")
    return CompletenessReview(domains=domains, items=found, summary=summary)


# derived requirements become test scenarios of the requirement they follow from (kind DERIVED only: recommendations and questions don't)
CATEGORY_CAP = {"idempotency": "idempotency", "deduplication": "idempotency", "delivery": "integration", "entitlements": "authorization",
                "money arithmetic": "boundary", "ordering": "event_ordering", "consent": "compliance_validation", "recovery": "dependency_failure"}


def derived_cases(review: CompletenessReview, reqs: list[Requirement], start: int, per_item: int = 3) -> list[Any]:
    from qa_core.schemas.planning import TestCase, Trace
    by_id = {r.id: r for r in reqs}
    out: list[TestCase] = []
    i = start
    for item in review.items:
        if item.kind != "DERIVED" or not item.requirement_ids:
            continue
        req = by_id.get(item.requirement_ids[0])
        if req is None:
            continue
        cap = CATEGORY_CAP.get(item.category, "api")
        oracle = item.oracles[0] if item.oracles else item.text
        for sc in item.scenarios[:per_item]:
            out.append(TestCase(id=f"TC-{i:03d}", title=f"{req.id}: {sc[:70]} → {oracle[:70]}", capability_id=cap, type="negative" if cap != "api" else "positive",
                                priority="P0" if item.severity == "critical" else "P1", preconditions=[sc], steps=["perform the action the requirement describes"],
                                expected=list(item.oracles) or [item.text], trace=Trace(node_ids=list(req.mapped_nodes), requirement_ids=[req.id],
                                                                                       notes=f"derived: {item.source}"),
                                automation_candidate=True, automation_target="pytest", generated_by="domain"))
            i += 1
    return out
