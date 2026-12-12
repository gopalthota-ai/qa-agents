"""Retrieval over graph nodes: BM25 lexical index with optional embedding re-ranking through the model gateway."""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from .graph.model import Node, NodeType
from .graph.store import GraphStore

_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]+|\d+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def tokenize(text: str) -> list[str]:
    out: list[str] = []
    for tok in _TOKEN.findall(text):
        for part in _CAMEL.split(tok):
            for sub in part.split("_"):
                if len(sub) > 1:
                    out.append(sub.lower())
    return out


def node_document(n: Node) -> str:
    bits = [n.name, n.id.replace(":", " ").replace("/", " ").replace(".", " "), n.path or ""]
    a = n.attrs
    for key in ("doc", "kind", "module", "path", "method", "handler", "suite", "framework"):
        if a.get(key):
            bits.append(str(a[key]))
    for key in ("params", "fields", "decorators", "bases", "sensitive_fields", "columns", "mentions"):
        if a.get(key):
            bits.append(" ".join(map(str, a[key])))
    if a.get("tenant_scoped"):
        bits.append("tenant scoped multi-tenant")
    if a.get("authenticated"):
        bits.append("authenticated auth")
    return " ".join(bits)


@dataclass
class Hit:
    node: Node
    score: float


class LexicalIndex:
    def __init__(self, nodes: list[Node], k1: float = 1.5, b: float = 0.75):
        self.nodes = nodes
        self.k1, self.b = k1, b
        self.docs = [Counter(tokenize(node_document(n))) for n in nodes]
        self.lens = [sum(d.values()) for d in self.docs]
        self.avg = sum(self.lens) / len(self.lens) if self.lens else 1.0
        df: Counter = Counter()
        for d in self.docs:
            df.update(d.keys())
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int = 10, types: set[NodeType] | None = None) -> list[Hit]:
        q = tokenize(query)
        hits: list[Hit] = []
        for i, d in enumerate(self.docs):
            if types and self.nodes[i].type not in types:
                continue
            s = 0.0
            for t in q:
                if t not in d:
                    continue
                tf = d[t]
                s += self.idf.get(t, 0) * tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * self.lens[i] / self.avg))
            if s > 0:
                hits.append(Hit(self.nodes[i], s))
        hits.sort(key=lambda h: -h.score)
        return hits[:k]


class Retriever:
    """Hybrid retrieval. Embeddings are optional and only used when a gateway is supplied and healthy."""

    def __init__(self, store: GraphStore, snapshot_id: str, gateway=None, types: set[NodeType] | None = None):
        wanted = types or {NodeType.SYMBOL, NodeType.ENDPOINT, NodeType.TABLE, NodeType.TEST, NodeType.FLAG, NodeType.COMPONENT,
                           NodeType.MODULE, NodeType.MIGRATION, NodeType.CONFIG}
        self.nodes = [n for n in store.nodes(snapshot_id) if n.type in wanted]
        self.lex = LexicalIndex(self.nodes)
        self.gateway = gateway
        self._emb: list[list[float]] | None = None

    def _embeddings(self) -> list[list[float]] | None:
        if self.gateway is None:
            return None
        if self._emb is None:
            try:
                self._emb = self.gateway.embed([node_document(n)[:1000] for n in self.nodes])
            except Exception:  # noqa: BLE001  embeddings are best-effort
                self._emb = []
        return self._emb or None

    def search(self, query: str, k: int = 10, types: set[NodeType] | None = None) -> list[Hit]:
        lex = self.lex.search(query, k=max(k * 3, 20), types=types)
        emb = self._embeddings()
        if not emb:
            return lex[:k]
        try:
            qv = self.gateway.embed([query])[0]
        except Exception:  # noqa: BLE001
            return lex[:k]
        idx = {id(n): i for i, n in enumerate(self.nodes)}
        rescored = []
        top = max((h.score for h in lex), default=1.0) or 1.0
        for h in lex:
            v = emb[idx[id(h.node)]]
            cos = sum(a * b for a, b in zip(qv, v, strict=False)) / ((math.sqrt(sum(a * a for a in qv)) * math.sqrt(sum(b * b for b in v))) or 1)
            rescored.append(Hit(h.node, 0.6 * h.score / top + 0.4 * cos))
        rescored.sort(key=lambda h: -h.score)
        return rescored[:k]


def evaluate(retriever: Retriever, cases: list[dict], k: int = 10) -> dict:
    """cases: [{query, expected: [node ids]}] -> recall@k, MRR."""
    recalls, rr = [], []
    misses = []
    for c in cases:
        hits = [h.node.id for h in retriever.search(c["query"], k=k)]
        exp = set(c["expected"])
        found = exp & set(hits)
        recalls.append(len(found) / len(exp) if exp else 1.0)
        rank = next((i + 1 for i, h in enumerate(hits) if h in exp), None)
        rr.append(1 / rank if rank else 0.0)
        if found != exp:
            misses.append({"query": c["query"], "missing": sorted(exp - found), "top": hits[:5]})
    n = len(cases) or 1
    return {"k": k, "cases": len(cases), "recall": round(sum(recalls) / n, 3), "mrr": round(sum(rr) / n, 3), "misses": misses}
