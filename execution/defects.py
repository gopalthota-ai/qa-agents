"""Defect drafts from PRODUCT_DEFECT classifications: severity by policy, RCA hypotheses from the graph, deduplication."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import yaml

from intelligence.graph.model import EdgeType
from qa_core.paths import DATA
from qa_core.schemas import Defect, ExecutionResult, FailureClass, FailureClassification
from qa_core.security.redact import redact

DEFAULT_POLICY = DATA / "policies" / "defects.yaml"


def load_severity_policy(path: Path | None = None) -> dict[str, str]:
    p = path or DEFAULT_POLICY
    if not p.exists():
        return {}
    doc = yaml.safe_load(p.read_text()) or {}
    return {str(k): str(v) for k, v in (doc.get("severity_by_capability") or {}).items()}


def _meta_for(test_meta: dict[str, dict], result_id: str) -> dict:
    """Generated-test metadata for a result id; result ids carry a `test:` prefix and a repo-relative path, bundle keys may not."""
    if result_id in test_meta:
        return test_meta[result_id]
    tail = result_id.split("::", 1)[-1]
    for k, v in test_meta.items():
        if k.endswith("::" + tail) or k.split("::", 1)[-1] == tail:
            return v
    return {}


def _normalize(msg: str) -> str:
    msg = re.sub(r"0x[0-9a-f]+|\b\d+(\.\d+)?\b", "N", msg)
    return re.sub(r"\s+", " ", msg).strip()[:300]


# classes that get a defect draft: confirmed product defects, suspected ones (marked for triage) and contract mismatches (capped at S3)
DEFECT_CLASSES = {FailureClass.PRODUCT_DEFECT, FailureClass.SUSPECTED_PRODUCT_DEFECT, FailureClass.CONTRACT_MISMATCH}


def draft_defects(product_id: str, results: list[ExecutionResult], classifications: list[FailureClassification], test_meta: dict[str, dict],
                  changed_symbols: list[str], store=None, snap=None, authors: dict[str, list[str]] | None = None, policy: dict[str, str] | None = None) -> list[Defect]:
    policy = policy if policy is not None else load_severity_policy()
    by_test = {c.test_id: c for c in classifications}
    out: dict[str, Defect] = {}
    for r in results:
        c = by_test.get(r.test_id)
        if c is None or c.failure_class not in DEFECT_CLASSES:
            continue
        meta = _meta_for(test_meta, r.test_id)
        cap = meta.get("capability_id") or "regression"
        severity = policy.get(cap, policy.get("default", "S3"))
        if c.failure_class == FailureClass.CONTRACT_MISMATCH:
            severity = max(severity, "S3")          # the API works but disagrees with its description: never above S3
        nodes = list(meta.get("node_ids") or [])
        hypotheses: list[str] = []
        suspects: list[str] = []
        if store is not None and snap is not None:
            for n in nodes:
                handlers = [e.dst for e in store.edges(snap.id, src=n, type=EdgeType.ROUTES_TO)]
                for h in handlers:
                    reach = _reach(store, snap.id, h, set(changed_symbols))
                    for s in reach:
                        hypotheses.append(f"{n} is served by {h}, which depends on changed symbol {s}")
                        suspects.append(s)
            for s in changed_symbols:
                if s not in suspects and (not nodes or any(s.split(":", 1)[-1].split(".")[0] in n for n in nodes)):
                    hypotheses.append(f"changed symbol {s} is in the change set")
        if not hypotheses:
            hypotheses = [f"failing assertion in {r.test_id}: {c.message[:160]}"] + [f"changed symbol {s}" for s in changed_symbols[:5]]
        key = hashlib.sha256(f"{cap}|{_normalize(r.message)}".encode()).hexdigest()[:16]
        owners = sorted({a for s in (suspects or changed_symbols) for a in (authors or {}).get(s, [])})[:3]
        if key in out:
            d = out[key]
            d.test_ids.append(r.test_id); d.evidence_ids += r.evidence_ids; d.job_ids = sorted(set(d.job_ids) | {r.job_id})
            continue
        prefix = {FailureClass.SUSPECTED_PRODUCT_DEFECT: "Suspected: ", FailureClass.CONTRACT_MISMATCH: "Contract: "}.get(c.failure_class, "")
        title = f"[{severity}] {prefix}{cap}: {r.test_id.split('::')[-1].replace('_', ' ')}"
        evidence_lines = [f"evidence: {e}" for e in c.evidence]
        out[key] = Defect(product_id=product_id, title=title[:140], severity=severity, classification=c.failure_class, test_ids=[r.test_id], capability_ids=[cap],
                          evidence_ids=list(r.evidence_ids), job_ids=[r.job_id], message=redact(c.message[:1000] or r.message[:1000]),
                          rca_hypotheses=[*evidence_lines, *hypotheses][:8], changed_symbols=sorted(set(suspects or changed_symbols))[:10],
                          suspected_owners=owners, dedupe_key=key)
    return list(out.values())


def _reach(store, snapshot_id: str, start: str, targets: set[str], max_depth: int = 6) -> list[str]:
    """Changed symbols reachable from `start` along CALLS/IMPORTS edges (forward dependency walk)."""
    seen = {start}
    frontier = [(start, 0)]
    hits: list[str] = []
    while frontier:
        nid, d = frontier.pop(0)
        if nid in targets and nid != start:
            hits.append(nid)
        if d >= max_depth:
            continue
        for e in store.edges(snapshot_id, src=nid):
            if e.type in (EdgeType.CALLS, EdgeType.IMPORTS, EdgeType.CONTAINS) and e.dst not in seen:
                seen.add(e.dst)
                frontier.append((e.dst, d + 1))
    return hits


def render_defect(d: Defect) -> str:
    L = [f"# {d.title}", "", f"Severity **{d.severity}** · status {d.status} · dedupe `{d.dedupe_key}`", "", "## Failing tests", *[f"- `{t}`" for t in d.test_ids], "",
         "## Observed", "```", d.message, "```", "", "## Root-cause hypotheses (from the product graph)", *[f"- {h}" for h in d.rca_hypotheses], "",
         "## Changed symbols in scope", *[f"- `{s}`" for s in d.changed_symbols], ""]
    if d.suspected_owners:
        L += ["## Suggested owners", *[f"- {o}" for o in d.suspected_owners], ""]
    L += ["## Evidence", *[f"- {e}" for e in d.evidence_ids[:10]], f"- jobs: {', '.join(d.job_ids)}", ""]
    return "\n".join(L)
