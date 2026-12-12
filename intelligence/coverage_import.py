"""Import coverage data as COVERS edges with COVERAGE provenance (coverage.py JSON with contexts, or lcov)."""
from __future__ import annotations

import json
import re
from pathlib import Path

from intelligence.graph.model import Edge, EdgeType, Node, NodeType
from intelligence.graph.store import GraphStore
from qa_core.schemas.common import Provenance


def _symbols_by_path(store: GraphStore, snapshot_id: str) -> dict[str, list[Node]]:
    out: dict[str, list[Node]] = {}
    for n in store.nodes(snapshot_id, type=NodeType.SYMBOL):
        if n.path and n.span:
            out.setdefault(n.path, []).append(n)
    return out


def _owner(symbols: list[Node], line: int) -> Node | None:
    best = None
    for s in symbols:
        a, b = s.span or (0, 0)
        if a <= line <= b and (best is None or (b - a) < ((best.span or (0, 0))[1] - (best.span or (0, 0))[0])):
            best = s
    return best


def import_coverage_json(store: GraphStore, snapshot_id: str, path: Path, path_prefix: str = "") -> dict[str, int]:
    """coverage.py: `coverage json --show-contexts`. Context ids look like 'tests/test_x.py::test_y|run'."""
    data = json.loads(path.read_text())
    syms = _symbols_by_path(store, snapshot_id)
    tests = store.nodes(snapshot_id, type=NodeType.TEST)
    known_tests = {n.id for n in tests}
    # dotted labels (coverage.py dynamic_context=test_function): "tests.test_x.test_y" -> test id
    dotted = {f"{n.attrs.get('module')}." + n.id.split("::", 1)[1].replace("::", "."): n.id for n in tests if n.attrs.get("module")}
    edges: list[Edge] = []
    ratios: dict[str, tuple[int, int]] = {}
    stats = {"files": 0, "covers_edges": 0, "contexts": 0}
    for file, info in data.get("files", {}).items():
        rel = file[len(path_prefix):] if path_prefix and file.startswith(path_prefix) else file
        rel = rel.lstrip("./")
        if rel not in syms:
            continue
        stats["files"] += 1
        executed = set(info.get("executed_lines", []))
        for s in syms[rel]:
            a, b = s.span or (0, 0)
            tot = max(1, b - a + 1)
            ratios[s.id] = (len([ln for ln in executed if a <= ln <= b]), tot)
        for line, ctxs in (info.get("contexts") or {}).items():
            owner = _owner(syms[rel], int(line))
            if owner is None:
                continue
            for ctx in ctxs:
                if not ctx or ctx.startswith("|"):
                    continue
                label = ctx.split("|")[0]
                if "::" in label:
                    test_path, _, rest = label.partition("::")
                    tid = f"test:{test_path}::{rest}"
                else:
                    tid = dotted.get(label, "")
                if tid not in known_tests:
                    continue
                stats["contexts"] += 1
                edges.append(Edge(src=tid, dst=owner.id, type=EdgeType.COVERS, provenance=Provenance.COVERAGE, confidence=0.95,
                                  path=rel, attrs={"source": "coverage.py"}))
    # dedupe
    uniq = {(e.src, e.dst): e for e in edges}
    keep = list(uniq.values())
    store.add_edges(snapshot_id, keep)
    stats["covers_edges"] = len(keep)
    # coverage ratio attribute on symbols
    updates = []
    for sid, (hit, tot) in ratios.items():
        n = store.node(snapshot_id, sid)
        if n:
            n.attrs["coverage_ratio"] = round(hit / tot, 3)
            updates.append(n)
    store.add_nodes(snapshot_id, updates)
    return stats


_SF = re.compile(r"^SF:(.*)$")
_DA = re.compile(r"^DA:(\d+),(\d+)")


def import_lcov(store: GraphStore, snapshot_id: str, path: Path, path_prefix: str = "") -> dict[str, int]:
    """lcov.info (vitest/jest/playwright coverage). No per-test contexts: only coverage_ratio attributes."""
    syms = _symbols_by_path(store, snapshot_id)
    current: str | None = None
    hits: dict[str, set[int]] = {}
    for line in path.read_text().splitlines():
        if m := _SF.match(line):
            f = m.group(1)
            current = f[len(path_prefix):] if path_prefix and f.startswith(path_prefix) else f
            hits.setdefault(current, set())
        elif current and (m := _DA.match(line)) and int(m.group(2)) > 0:
            hits[current].add(int(m.group(1)))
    updates = []
    for rel, lines in hits.items():
        for s in syms.get(rel, []):
            a, b = s.span or (0, 0)
            s.attrs["coverage_ratio"] = round(len([x for x in lines if a <= x <= b]) / max(1, b - a + 1), 3)
            updates.append(s)
    store.add_nodes(snapshot_id, updates)
    return {"files": len(hits), "symbols": len(updates)}
