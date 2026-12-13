"""Impact queries over a snapshot: who depends on a node (reverse reachability), bounded depth, with provenance."""
from __future__ import annotations

from dataclasses import dataclass, field

from .graph.model import EdgeType, Node, NodeType
from .graph.store import GraphStore

# Edges whose *source* is affected when *destination* changes (dependant -> dependency).
REVERSE_TYPES = {EdgeType.CALLS, EdgeType.IMPORTS, EdgeType.ROUTES_TO, EdgeType.COVERS, EdgeType.CONSUMES, EdgeType.READS,
                 EdgeType.WRITES, EdgeType.GUARDED_BY, EdgeType.DEFINES, EdgeType.MIGRATES, EdgeType.DEPENDS_ON}
# Edges whose *destination* is affected when *source* changes (owner -> part).
FORWARD_TYPES = {EdgeType.CONTAINS}


@dataclass
class Impacted:
    node: Node
    depth: int
    via: list[str] = field(default_factory=list)   # edge types along the path
    confidence: float = 1.0


@dataclass
class ImpactResult:
    seeds: list[str]
    impacted: list[Impacted]
    tests: list[Impacted]
    endpoints: list[Impacted]
    tables: list[Impacted]
    boundaries: list[str]
    flags: list[str]
    truncated: bool = False

    def ids(self) -> set[str]:
        return {i.node.id for i in self.impacted}


def impact(store: GraphStore, snapshot_id: str, seeds: list[str], max_depth: int = 6, max_nodes: int = 2000,
           include_co_change: bool = False) -> ImpactResult:
    out_adj, in_adj = store.adjacency(snapshot_id)
    seen: dict[str, Impacted] = {}
    frontier: list[tuple[str, int, list[str], float, bool]] = [(s, 0, [], 1.0, True) for s in seeds]
    truncated = False
    while frontier:
        nid, depth, via, conf, expand = frontier.pop(0)
        if nid in seen and seen[nid].depth <= depth:
            continue
        node = store.node(snapshot_id, nid)
        if node is None:
            continue
        seen[nid] = Impacted(node=node, depth=depth, via=via, confidence=conf)
        if len(seen) >= max_nodes:
            truncated = True
            break
        if depth >= max_depth or not expand:
            continue
        # dependants: edges pointing at nid
        for e in in_adj.get(nid, []):
            if e.type == EdgeType.DEFINES and (e.src.startswith("module:") or (store.node(snapshot_id, e.src) or Node(id="", type=NodeType.FILE, name="")).attrs.get("kind") == "variable"):
                continue  # a flag/table changing does not change the dict or module that declares it
            if e.type in REVERSE_TYPES:
                hop = 0 if e.type in (EdgeType.ROUTES_TO, EdgeType.COVERS, EdgeType.CONSUMES) else 1
                frontier.append((e.src, depth + hop, [*via, e.type.value], conf * e.confidence, True))
            elif e.type == EdgeType.CONTAINS and e.src.startswith("symbol:") and nid.startswith("symbol:"):
                # a nested function (closure) changed -> its enclosing function changed
                frontier.append((e.src, depth, [*via, "ENCLOSES"], conf, True))
            elif include_co_change and e.type == EdgeType.CO_CHANGES:
                frontier.append((e.src, depth + 1, [*via, e.type.value], conf * e.confidence * 0.5, True))
        for e in out_adj.get(nid, []):
            if e.type == EdgeType.CONTAINS and node.type in (NodeType.FILE, NodeType.MODULE) and depth == 0:
                frontier.append((e.dst, depth, [*via, "CONTAINS"], conf, True))  # a changed file changes its members
            elif e.type == EdgeType.DEFINES and depth == 0 and (node.type == NodeType.MODULE or node.attrs.get("kind") == "variable"):
                frontier.append((e.dst, depth + 1, [*via, "DEFINES"], conf * e.confidence, True))  # flag definitions changed
            elif include_co_change and e.type == EdgeType.CO_CHANGES:
                frontier.append((e.dst, depth + 1, [*via, e.type.value], conf * e.confidence * 0.5, True))
        # tables/flags/boundaries/external dependencies the changed thing touches are "affected scope": recorded, never expanded
        if depth == 0:
            for e in out_adj.get(nid, []):
                if e.type in (EdgeType.READS, EdgeType.WRITES, EdgeType.GUARDED_BY, EdgeType.SCOPED_BY, EdgeType.DEFINES, EdgeType.MIGRATES) or (
                        e.type == EdgeType.CALLS and e.dst.startswith("dependency:")):
                    frontier.append((e.dst, depth + 1, [*via, e.type.value], conf * e.confidence, False))
    # an impacted endpoint whose request runs through a model call is an AI feature: the model dependency is affected scope
    for ep in [i for i in list(seen.values()) if i.node.type == NodeType.ENDPOINT]:
        for dep in _llm_reached(store, snapshot_id, ep.node.id, out_adj):
            if dep not in seen and (dn := store.node(snapshot_id, dep)) is not None:
                seen[dep] = Impacted(node=dn, depth=ep.depth + 1, via=[*ep.via, "AI_FEATURE"], confidence=ep.confidence * 0.8)
    impacted = [i for i in seen.values() if i.node.id not in seeds]
    boundaries = sorted({e.dst for i in seen.values() for e in out_adj.get(i.node.id, []) if e.type == EdgeType.SCOPED_BY})
    flags = sorted({e.dst for i in seen.values() for e in out_adj.get(i.node.id, []) if e.type == EdgeType.GUARDED_BY})
    return ImpactResult(
        seeds=seeds, impacted=impacted,
        tests=[i for i in impacted if i.node.type == NodeType.TEST],
        endpoints=[i for i in seen.values() if i.node.type == NodeType.ENDPOINT],
        tables=[i for i in seen.values() if i.node.type == NodeType.TABLE],
        boundaries=boundaries, flags=flags, truncated=truncated)


def fan_in(store: GraphStore, snapshot_id: str) -> dict[str, int]:
    _, in_adj = store.adjacency(snapshot_id, {EdgeType.CALLS, EdgeType.IMPORTS, EdgeType.CONSUMES, EdgeType.ROUTES_TO})
    return {k: len(v) for k, v in in_adj.items()}


def evaluate_impact(store: GraphStore, snapshot_id: str, cases: list[dict]) -> dict:
    """cases: [{name, seeds, expected: [ids], critical: [ids], forbidden: [ids]}] -> recall, precision, critical recall."""
    tp = fp = fn = crit_hit = crit_total = 0
    failures = []
    for c in cases:
        r = impact(store, snapshot_id, c["seeds"], max_depth=c.get("depth", 6))
        got = {i.node.id for i in r.impacted if i.node.type in (NodeType.ENDPOINT, NodeType.TEST, NodeType.SYMBOL, NodeType.TABLE,
                                                                 NodeType.MIGRATION, NodeType.FLAG, NodeType.COMPONENT)}
        got |= {e.node.id for e in r.endpoints} | {t.node.id for t in r.tables} | set(r.flags)
        exp = set(c.get("expected", []))
        crit = set(c.get("critical", exp))
        forb = set(c.get("forbidden", []))
        tp += len(got & exp); fn += len(exp - got)
        # precision is only measurable on cases whose golden is complete for the kinds it names
        if c.get("complete"):
            kinds = {x.split(":")[0] for x in exp}
            fp += len({g for g in got if g.split(":")[0] in kinds} - exp)
        crit_hit += len(crit & got); crit_total += len(crit)
        if exp - got or forb & got:
            failures.append({"case": c.get("name"), "missing": sorted(exp - got), "forbidden_hit": sorted(forb & got)})
    complete_tp = sum(len(set(c.get("expected", [])) & {i.node.id for i in impact(store, snapshot_id, c["seeds"], max_depth=c.get("depth", 6)).impacted}
                          | set(c.get("expected", [])) & set()) for c in cases if c.get("complete"))
    return {"cases": len(cases), "recall": round(tp / (tp + fn), 3) if tp + fn else 1.0,
            "precision_on_complete_cases": round(complete_tp / (complete_tp + fp), 3) if complete_tp + fp else None,
            "critical_recall": round(crit_hit / crit_total, 3) if crit_total else 1.0, "failures": failures}


def _llm_reached(store: GraphStore, snapshot_id: str, endpoint_id: str, out_adj, depth: int = 5) -> list[str]:
    frontier = [e.dst for e in out_adj.get(endpoint_id, []) if e.type == EdgeType.ROUTES_TO]
    seen: set[str] = set()
    found: list[str] = []
    for _ in range(depth + 1):
        nxt: list[str] = []
        for sid in frontier:
            if sid in seen:
                continue
            seen.add(sid)
            for e in out_adj.get(sid, []):
                if e.type != EdgeType.CALLS:
                    continue
                if e.dst.startswith("dependency:"):
                    n = store.node(snapshot_id, e.dst)
                    if n is not None and n.attrs.get("kind") == "llm" and e.dst not in found:
                        found.append(e.dst)
                elif e.dst.startswith("symbol:"):
                    nxt.append(e.dst)
        frontier = nxt
    return found
