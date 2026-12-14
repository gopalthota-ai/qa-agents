"""SQLite graph store with per-(product, branch, sha) snapshots. Standard library only."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from .model import Edge, EdgeType, Node, NodeType, Snapshot

_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (id TEXT PRIMARY KEY, product_id TEXT, branch TEXT, sha TEXT, doc TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS snap_pb ON snapshots(product_id, branch);
CREATE TABLE IF NOT EXISTS nodes (snapshot_id TEXT, id TEXT, type TEXT, name TEXT, path TEXT, doc TEXT NOT NULL,
  PRIMARY KEY (snapshot_id, id));
CREATE INDEX IF NOT EXISTS nodes_path ON nodes(snapshot_id, path);
CREATE INDEX IF NOT EXISTS nodes_type ON nodes(snapshot_id, type);
CREATE TABLE IF NOT EXISTS edges (snapshot_id TEXT, src TEXT, dst TEXT, type TEXT, path TEXT, doc TEXT NOT NULL,
  PRIMARY KEY (snapshot_id, src, dst, type));
CREATE INDEX IF NOT EXISTS edges_dst ON edges(snapshot_id, dst);
CREATE INDEX IF NOT EXISTS edges_path ON edges(snapshot_id, path);
"""


class GraphStore:
    def __init__(self, path: Path | str = ":memory:") -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.executescript(_SCHEMA)

    # -- snapshots -------------------------------------------------------------------------------
    def save_snapshot(self, snap: Snapshot) -> None:
        self.conn.execute("INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?, ?, ?)",
                          (snap.id, snap.product_id, snap.branch, snap.sha, snap.model_dump_json()))
        self.conn.commit()

    def snapshot(self, snapshot_id: str) -> Snapshot | None:
        row = self.conn.execute("SELECT doc FROM snapshots WHERE id = ?", (snapshot_id,)).fetchone()
        return Snapshot.model_validate_json(row[0]) if row else None

    def latest_snapshot(self, product_id: str, branch: str | None = None) -> Snapshot | None:
        q = "SELECT doc FROM snapshots WHERE product_id = ?" + (" AND branch = ?" if branch else "")
        rows = self.conn.execute(q, (product_id, branch) if branch else (product_id,)).fetchall()
        snaps = [Snapshot.model_validate_json(r[0]) for r in rows]
        if not branch:
            # `ref:<sha>` snapshots index a past commit for change analysis; they are never the product's current state
            snaps = [s for s in snaps if not (s.branch or "").startswith("ref:")] or snaps
        return max(snaps, key=lambda s: s.analyzed_at) if snaps else None

    def list_snapshots(self, product_id: str | None = None) -> list[Snapshot]:
        q, args = "SELECT doc FROM snapshots", ()
        if product_id:
            q, args = q + " WHERE product_id = ?", (product_id,)
        return sorted((Snapshot.model_validate_json(r[0]) for r in self.conn.execute(q, args)), key=lambda s: s.analyzed_at)

    def clone_snapshot(self, src_id: str, dst: Snapshot) -> None:
        """Copy all nodes/edges of src into a new snapshot (basis for incremental re-index)."""
        self.save_snapshot(dst)
        self.conn.execute("INSERT OR REPLACE INTO nodes SELECT ?, id, type, name, path, doc FROM nodes WHERE snapshot_id = ?",
                          (dst.id, src_id))
        self.conn.execute("INSERT OR REPLACE INTO edges SELECT ?, src, dst, type, path, doc FROM edges WHERE snapshot_id = ?",
                          (dst.id, src_id))
        self.conn.commit()

    def delete_snapshot(self, snapshot_id: str) -> None:
        for t in ("nodes", "edges"):
            self.conn.execute(f"DELETE FROM {t} WHERE snapshot_id = ?", (snapshot_id,))
        self.conn.execute("DELETE FROM snapshots WHERE id = ?", (snapshot_id,))
        self.conn.commit()

    # -- writes ----------------------------------------------------------------------------------
    def add_nodes(self, snapshot_id: str, nodes: Iterable[Node]) -> None:
        """Upsert. A later bare reference (e.g. `table:users` seen in SQL) merges into, never erases, a richer definition."""
        rows = []
        for n in nodes:
            cur = self.conn.execute("SELECT doc FROM nodes WHERE snapshot_id = ? AND id = ?", (snapshot_id, n.id)).fetchone()
            if cur:
                old = Node.model_validate_json(cur[0])
                merged = old.model_copy(update={"attrs": {**old.attrs, **n.attrs}, "path": n.path or old.path, "span": n.span or old.span,
                                                "lang": n.lang or old.lang, "tier": n.tier or old.tier})
                n = merged
            rows.append((snapshot_id, n.id, n.type.value, n.name, n.path, n.model_dump_json()))
        self.conn.executemany("INSERT OR REPLACE INTO nodes VALUES (?, ?, ?, ?, ?, ?)", rows)
        self.conn.commit()

    def add_edges(self, snapshot_id: str, edges: Iterable[Edge]) -> None:
        self.conn.executemany("INSERT OR REPLACE INTO edges VALUES (?, ?, ?, ?, ?, ?)",
                              [(snapshot_id, e.src, e.dst, e.type.value, e.path, e.model_dump_json()) for e in edges])
        self.conn.commit()

    def remove_path(self, snapshot_id: str, path: str) -> None:
        """Invalidate everything a file produced: its nodes and every edge it emitted."""
        self.conn.execute("DELETE FROM nodes WHERE snapshot_id = ? AND path = ?", (snapshot_id, path))
        self.conn.execute("DELETE FROM edges WHERE snapshot_id = ? AND path = ?", (snapshot_id, path))
        self.conn.commit()

    def prune_dangling(self, snapshot_id: str) -> int:
        cur = self.conn.execute(
            "DELETE FROM edges WHERE snapshot_id = ? AND (dst NOT IN (SELECT id FROM nodes WHERE snapshot_id = ?) "
            "OR src NOT IN (SELECT id FROM nodes WHERE snapshot_id = ?))", (snapshot_id, snapshot_id, snapshot_id))
        self.conn.commit()
        return cur.rowcount

    # -- reads -----------------------------------------------------------------------------------
    def node(self, snapshot_id: str, node_id: str) -> Node | None:
        row = self.conn.execute("SELECT doc FROM nodes WHERE snapshot_id = ? AND id = ?", (snapshot_id, node_id)).fetchone()
        return Node.model_validate_json(row[0]) if row else None

    def nodes(self, snapshot_id: str, type: NodeType | None = None, path: str | None = None) -> list[Node]:
        q, args = "SELECT doc FROM nodes WHERE snapshot_id = ?", [snapshot_id]
        if type:
            q += " AND type = ?"; args.append(type.value)
        if path:
            q += " AND path = ?"; args.append(path)
        return [Node.model_validate_json(r[0]) for r in self.conn.execute(q, args)]

    def edges(self, snapshot_id: str, src: str | None = None, dst: str | None = None,
              type: EdgeType | None = None) -> list[Edge]:
        q, args = "SELECT doc FROM edges WHERE snapshot_id = ?", [snapshot_id]
        if src:
            q += " AND src = ?"; args.append(src)
        if dst:
            q += " AND dst = ?"; args.append(dst)
        if type:
            q += " AND type = ?"; args.append(type.value)
        return [Edge.model_validate_json(r[0]) for r in self.conn.execute(q, args)]

    def adjacency(self, snapshot_id: str, types: set[EdgeType] | None = None) -> tuple[dict[str, list[Edge]], dict[str, list[Edge]]]:
        out: dict[str, list[Edge]] = defaultdict(list)
        inc: dict[str, list[Edge]] = defaultdict(list)
        for e in self.edges(snapshot_id):
            if types and e.type not in types:
                continue
            out[e.src].append(e)
            inc[e.dst].append(e)
        return out, inc

    def counts(self, snapshot_id: str) -> dict[str, int]:
        c: dict[str, int] = {}
        for (t, n) in self.conn.execute("SELECT type, COUNT(*) FROM nodes WHERE snapshot_id = ? GROUP BY type", (snapshot_id,)):
            c[f"nodes.{t}"] = n
        for (t, n) in self.conn.execute("SELECT type, COUNT(*) FROM edges WHERE snapshot_id = ? GROUP BY type", (snapshot_id,)):
            c[f"edges.{t}"] = n
        return c

    def search_names(self, snapshot_id: str, needle: str, limit: int = 20) -> list[Node]:
        rows = self.conn.execute("SELECT doc FROM nodes WHERE snapshot_id = ? AND (name LIKE ? OR id LIKE ?) LIMIT ?",
                                 (snapshot_id, f"%{needle}%", f"%{needle}%", limit))
        return [Node.model_validate_json(r[0]) for r in rows]

    def dump(self, snapshot_id: str) -> dict:
        return {"nodes": [json.loads(r[0]) for r in self.conn.execute("SELECT doc FROM nodes WHERE snapshot_id = ?", (snapshot_id,))],
                "edges": [json.loads(r[0]) for r in self.conn.execute("SELECT doc FROM edges WHERE snapshot_id = ?", (snapshot_id,))]}
