"""Router mount prefixes across files.

A route's path in its own file (`@router.get("/users")`) is not its served path when the router is mounted elsewhere
(`app.include_router(admin.router, prefix="/api/admin")`). The analyzers record each endpoint's router and each mount;
this module composes mount chains after all files are analyzed and renames endpoints to their served paths.
"""

from __future__ import annotations

import re

from .analyzers.base import FileAnalysis
from .graph.model import NodeType


def _same(a: str, b: str) -> bool:
    return a == b or a.endswith("." + b) or b.endswith("." + a)


def resolve_prefix(router: str, mounts: list[list], _depth: int = 0) -> tuple[str, bool] | None:
    """Return (mount prefix chain, replaces own prefix) for a router, or None when it is never mounted."""
    if _depth > 8:
        return None
    for owner, target, prefix, replace in mounts:
        if _same(router, target) and not _same(owner, target):
            parent = resolve_prefix(owner, mounts, _depth + 1)
            return ((parent[0] if parent else "") + prefix, bool(replace))
    return None


def apply_mounts(analyses: list[FileAnalysis], mounts: list[list]) -> int:
    """Rename endpoint nodes (and edges that name them) to their mounted paths. Returns how many endpoints moved."""
    if not mounts:
        return 0
    moved = 0
    for fa in analyses:
        rename: dict[str, str] = {}
        for n in fa.nodes:
            if n.type != NodeType.ENDPOINT or "router" not in n.attrs:
                continue
            chain = resolve_prefix(n.attrs["router"], mounts)
            if chain is None:
                continue
            prefix, replace = chain
            full = (prefix + ("" if replace else n.attrs.get("own_prefix", "")) + n.attrs.get("route_path", "")).rstrip("/") or "/"
            full = re.sub(r"/{2,}", "/", full)
            if full == n.attrs.get("path"):
                continue
            method = n.attrs.get("method", n.name.split(" ", 1)[0])
            new_id = f"endpoint:{method} {full}"
            rename[n.id] = new_id
            n.id, n.name = new_id, f"{method} {full}"
            n.attrs.update({"path": full, "pattern": re.sub(r"\{[^}]*\}", "{}", full), "path_params": re.findall(r"\{([^}:]+)", full)})
            moved += 1
        if rename:
            for e in fa.edges:
                e.src = rename.get(e.src, e.src)
                e.dst = rename.get(e.dst, e.dst)
    return moved
