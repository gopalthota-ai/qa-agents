"""Score requirement-driven quality packages against answer keys.

A kit is a folder with `requirements/<DOC>.md` and `answer-key/<ID>.yaml` (ID = the doc name up to its second dash, e.g. REQ-01).
Packages are the JSON outputs of `qa feature analyze ... --out <packages>/<DOC>/`. Product data stays in the kit; this module is generic.

Checks per document (see the kit README): extraction, acceptance facts, code mapping, false coverage, test types, boundary values,
ambiguity detection (for keys with `must_detect_ambiguities`). Defect exposure needs execution and is reported as pending.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

ITEM = re.compile(r"^\s*([A-Z]{1,4}-?\d+)[.):]\s+(.+?)(?=^\s*[A-Z]{1,4}-?\d+[.):]\s|\Z)", re.MULTILINE | re.DOTALL)
WORD = re.compile(r"[a-z0-9]+")
STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "be", "is", "are", "must", "may", "can", "not", "no", "only", "any", "its", "it", "their", "that", "this", "as", "by", "at", "from", "every", "each"}


def _words(text: str) -> set[str]:
    return {w for w in WORD.findall(text.lower()) if w not in STOP and len(w) > 2}


def doc_items(doc: str) -> dict[str, str]:
    return {m.group(1): " ".join(m.group(2).split()) for m in ITEM.finditer(doc)}


def _match(item_text: str, reqs: list[dict]) -> list[dict]:
    """Package requirements that carry this item (by label or by text overlap). Several = the item was split."""
    w = _words(item_text)
    out = []
    for r in reqs:
        rw = _words(r.get("text", ""))
        if rw and len(w & rw) / max(1, len(rw)) >= 0.6:
            out.append(r)
    return out


def _latest_package(folder: Path) -> dict | None:
    files = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime)
    return json.loads(files[-1].read_text()) if files else None


def _links_for(pkg: dict, req_ids: set[str]) -> tuple[list[dict], list[str]]:
    cases = [c for c in pkg.get("test_cases", []) if set(c.get("trace", {}).get("requirement_ids", [])) & req_ids]
    links: list[str] = []
    for r in pkg.get("requirements", []):
        if r["id"] in req_ids:
            links += r.get("mapped_nodes", [])
    for t in pkg.get("traceability", []) or []:
        if t.get("requirement_id") in req_ids:
            # credited links: cases and existing tests only when RELEVANT (WEAK is shown, never counted); code when not UNRELATED
            links += [x["target"] for x in t.get("links", []) if x.get("verdict") == "RELEVANT" or (x.get("kind") == "code" and x.get("verdict") == "WEAK")]
    links += [n for c in cases for n in c.get("trace", {}).get("node_ids", [])]
    return cases, links


def score_doc(doc_path: Path, key: dict, pkg: dict) -> dict[str, Any]:
    items = doc_items(doc_path.read_text())
    reqs = pkg.get("requirements", [])
    res: dict[str, Any] = {"doc": doc_path.name, "requirements_found": len(reqs), "checks": {}, "problems": []}
    exp = key.get("requirements", {})
    lo, hi = exp.get("min", 0), exp.get("max", 999)
    res["checks"]["count_in_range"] = lo <= len(reqs) <= hi
    if not (lo <= len(reqs) <= hi):
        res["problems"].append(f"{len(reqs)} requirements extracted, expected {lo}-{hi}")
    if "must_detect_ambiguities" in key:
        amb = sum(len(r.get("ambiguities", [])) for r in reqs) + len((pkg.get("requirement_review") or {}).get("questions", []))
        flagged = sum(1 for r in reqs if r.get("ambiguities") or not r.get("testable", True))
        need = len(key["must_detect_ambiguities"])
        res["checks"]["ambiguities"] = round(min(1.0, amb / max(1, need)), 2)
        res["checks"]["all_flagged"] = flagged == len(reqs) and bool(reqs)
        if flagged < len(reqs):
            res["problems"].append(f"{len(reqs) - flagged} vague requirements not flagged as ambiguous")
        return res
    found = split = mapped = clean = 0
    tt_hits = tt_total = bv_hits = bv_total = acc_hits = acc_total = 0
    for label, spec in (key.get("items") or {}).items():
        text = items.get(label, "")
        matches = _match(text, reqs) if text else []
        if not matches:
            res["problems"].append(f"{label}: not extracted")
            continue
        found += 1
        split += len(matches) > 1
        ids = {m["id"] for m in matches}
        cases, links = _links_for(pkg, ids)
        if any(any(c.lower() in link.lower() for link in links) for c in spec.get("code_any", [])):
            mapped += 1
        else:
            res["problems"].append(f"{label}: not mapped to {spec.get('code_any', [])[:2]}")
        bad = sorted({link for link in links for pat in key.get("must_not_link", []) if pat.lower() in link.lower()})
        if bad:
            res["problems"].append(f"{label}: false coverage {bad[:3]}")
        else:
            clean += 1
        kinds = {c.get("capability_id", "") for c in cases} | {c.get("type", "") for c in cases}
        for t in spec.get("test_types", []):
            tt_total += 1
            tt_hits += t in kinds
        case_text = " ".join(f"{c.get('title', '')} {' '.join(c.get('steps', []))} {' '.join(c.get('expected', []))}" for c in cases).lower()
        for b in spec.get("boundary_values", []):
            bv_total += 1
            nums = re.findall(r"\d[\d,]*", b)
            bv_hits += bool(nums) and all(n.replace(",", "") in case_text.replace(",", "") for n in nums)
        acc = " ".join(a for m in matches for a in m.get("acceptance", [])).lower()
        for term in spec.get("acceptance_must_mention", []):
            acc_total += 1
            acc_hits += term.lower() in acc
    n = len(key.get("items") or {}) or 1
    res["checks"].update({
        "extraction": round(found / n, 2), "not_split": split == 0, "code_mapping": round(mapped / n, 2),
        "false_coverage_free": round(clean / max(1, found), 2),
        "test_types": round(tt_hits / tt_total, 2) if tt_total else None,
        "boundary_values": round(bv_hits / bv_total, 2) if bv_total else None,
        "acceptance_facts": round(acc_hits / acc_total, 2) if acc_total else None,
        "defect_exposure": "pending (needs execution)" if key.get("known_defects") else None,
    })
    return res


def run(kit: Path, packages: Path) -> dict[str, Any]:
    rows = []
    for doc in sorted((kit / "requirements").glob("*.md")):
        kid = "-".join(doc.stem.split("-")[:2])
        key_file = kit / "answer-key" / f"{kid}.yaml"
        pkg = _latest_package(packages / doc.stem)
        if not key_file.exists() or pkg is None:
            rows.append({"doc": doc.name, "checks": {}, "problems": ["missing answer key or package"]})
            continue
        rows.append(score_doc(doc, yaml.safe_load(key_file.read_text()), pkg))
    agg: dict[str, list[float]] = {}
    for r in rows:
        for k, v in r["checks"].items():
            if isinstance(v, bool):
                v = 1.0 if v else 0.0
            if isinstance(v, int | float):
                agg.setdefault(k, []).append(float(v))
    return {"documents": rows, "aggregate": {k: round(sum(v) / len(v), 2) for k, v in agg.items()}}


def render(result: dict[str, Any]) -> str:
    keys = ["extraction", "not_split", "code_mapping", "false_coverage_free", "test_types", "boundary_values", "acceptance_facts", "ambiguities"]
    out = ["| doc | " + " | ".join(keys) + " |", "|---|" + "---|" * len(keys)]
    for r in result["documents"]:
        c = r["checks"]
        out.append(f"| {r['doc'][:28]} | " + " | ".join("-" if c.get(k) is None else ("✓" if c[k] is True else "✗" if c[k] is False else str(c[k])) for k in keys) + " |")
    out.append("| **all** | " + " | ".join(str(result["aggregate"].get(k, "-")) for k in keys) + " |")
    out += ["", "Problems:"] + [f"- {r['doc'][:28]}: {p}" for r in result["documents"] for p in r["problems"][:6]]
    return "\n".join(out)
