"""Tier 1 for .sql files: CREATE TABLE definitions and table reads/writes (migrations)."""
from __future__ import annotations

from pathlib import Path

from intelligence.graph.model import Edge, EdgeType, Node, NodeType
from qa_core.schemas.common import Provenance

from .base import FileAnalysis
from .sqltext import created_tables, tables_in


def is_migration_path(rel: str) -> bool:
    low = rel.lower()
    return any(seg in low for seg in ("migration", "alembic/versions", "/db/versions", "flyway", "liquibase", "prisma/migrations"))


def analyze(root: Path, rel: str, source: bytes) -> FileAnalysis:
    text = source.decode("utf-8", "replace")
    fa = FileAnalysis(path=rel, lang="sql", tier=1, lines=text.count("\n") + 1)
    fa.nodes.append(Node(id=f"file:{rel}", type=NodeType.FILE, name=rel, path=rel, lang="sql", tier=1,
                         attrs={"lines": fa.lines}))
    owner = f"file:{rel}"
    if is_migration_path(rel):
        mid = f"migration:{rel}"
        fa.nodes.append(Node(id=mid, type=NodeType.MIGRATION, name=Path(rel).stem, path=rel, lang="sql", tier=1))
        fa.edges.append(Edge(src=f"file:{rel}", dst=mid, type=EdgeType.CONTAINS, path=rel))
        owner = mid
    for t, meta in created_tables(text).items():
        tid = f"table:{t}"
        fa.nodes.append(Node(id=tid, type=NodeType.TABLE, name=t, attrs=meta))
        fa.edges.append(Edge(src=owner, dst=tid, type=EdgeType.DEFINES, path=rel, provenance=Provenance.STATIC, confidence=0.95))
    reads, writes = tables_in(text)
    for t in reads:
        fa.edges.append(Edge(src=owner, dst=f"table:{t}", type=EdgeType.READS, path=rel, confidence=0.8))
        fa.nodes.append(Node(id=f"table:{t}", type=NodeType.TABLE, name=t))
    for t in writes:
        et = EdgeType.MIGRATES if owner.startswith("migration:") else EdgeType.WRITES
        fa.edges.append(Edge(src=owner, dst=f"table:{t}", type=et, path=rel, confidence=0.8))
        fa.nodes.append(Node(id=f"table:{t}", type=NodeType.TABLE, name=t))
    return fa
