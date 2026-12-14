"""Index a repository into a graph snapshot: full or incremental, with confidence scores and blind spots (plan §3)."""
from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from pathlib import Path

from qa_core.schemas.common import ConfidenceScores, new_id

from .analyzers import ANALYZER_VERSION, FileAnalysis, analyze_file, iter_source_files
from .analyzers.base import TEXT_LANGS, detect
from .analyzers.python_analyzer import module_name
from .graph.model import BlindSpot, Edge, EdgeType, Node, NodeType, Snapshot
from .graph.store import GraphStore
from .history import History, collect, git_branch, git_dirty, git_sha
from .mounts import apply_mounts
from .resolve import GlobalIndex, Resolver

SHARED_TYPES = {NodeType.TABLE, NodeType.FLAG, NodeType.PACKAGE, NodeType.BOUNDARY}
CODE_LANGS_TIER1 = {"python", "typescript", "tsx", "javascript", "sql"}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Indexer:
    def __init__(self, store: GraphStore, repo_root: Path, product_id: str, branch: str | None = None,
                 progress: Callable[[str], None] | None = None, history_days: int = 180):
        self.store, self.root, self.product_id = store, repo_root.resolve(), product_id
        self.branch = branch or git_branch(self.root) or "work"
        self.progress = progress or (lambda _m: None)
        self.history_days = history_days

    # -- public ----------------------------------------------------------------------------------
    def index(self, base: Snapshot | None = None) -> Snapshot:
        t0 = time.time()
        sha = git_sha(self.root) or "nogit"
        files: list[str] = []
        skipped: dict[str, int] = {}
        for rel, status in iter_source_files(self.root):
            if status == "ok":
                files.append(rel)
            else:
                skipped[status] = skipped.get(status, 0) + 1
        hashes = {rel: _sha((self.root / rel).read_bytes()) for rel in files}
        snap = Snapshot(id=new_id("snap"), product_id=self.product_id, branch=self.branch, sha=sha, analyzer_version=ANALYZER_VERSION)
        incremental = base is not None and base.analyzer_version == ANALYZER_VERSION and base.product_id == self.product_id
        if incremental and base is not None:
            changed = {rel for rel in files if hashes[rel] != base.file_hashes.get(rel)}
            deleted = set(base.file_hashes) - set(files)
            # a changed router mount moves endpoints in files that did not change: re-index everything
            if any(b"include_router" in (self.root / rel).read_bytes() or b"register_blueprint" in (self.root / rel).read_bytes()
                   for rel in changed if rel.endswith(".py")) or any(
                    n.attrs.get("mounts") for rel in deleted for n in self.store.nodes(base.id, path=rel, type=NodeType.MODULE)):
                incremental = False
        if incremental and base is not None:
            self.store.clone_snapshot(base.id, snap)
            neighbours = self._importers(snap.id, changed | deleted)
            to_analyze = sorted((changed | neighbours) - deleted)
            for rel in changed | deleted | neighbours:
                self.store.remove_path(snap.id, rel)
            self.progress(f"incremental: {len(changed)} changed, {len(deleted)} deleted, {len(neighbours)} dependants")
            mode = "incremental"
        else:
            self.store.save_snapshot(snap)
            to_analyze = files
            mode = "full"
        analyses: list[FileAnalysis] = []
        for i, rel in enumerate(to_analyze):
            analyses.append(analyze_file(self.root, rel))
            if i % 200 == 0:
                self.progress(f"analyzed {i}/{len(to_analyze)}")
        # router mounts: fresh analyses plus (incremental) mounts recorded on unchanged modules
        fresh = {fa.path for fa in analyses}
        mounts = [m for fa in analyses for m in fa.mounts] + [
            m for n in self.store.nodes(snap.id, type=NodeType.MODULE) if n.path not in fresh for m in n.attrs.get("mounts", [])]
        apply_mounts(analyses, mounts)
        # module attrs carry imports/exports/mounts for later incremental resolution
        for fa in analyses:
            for n in fa.nodes:
                if n.type == NodeType.MODULE and n.id == fa.module_id:
                    n.attrs.update({"imports": fa.imports, "exports": fa.exports, "mounts": fa.mounts})
            self.store.add_nodes(snap.id, fa.nodes)
            self.store.add_edges(snap.id, fa.edges)
        # resolution against the whole snapshot (store contents + fresh analyses)
        ix = GlobalIndex()
        for n in self.store.nodes(snap.id):
            ix.add_node(n)
        for fa in analyses:
            ix.add_analysis(fa)
        py_tops = {module_name(rel).split(".")[0] for rel in files if rel.endswith(".py")} - {""}
        res = Resolver(ix, py_tops).resolve(analyses)
        self.store.add_nodes(snap.id, res.nodes)
        self.store.add_edges(snap.id, res.edges)
        self._ensure_boundaries(snap.id)
        self._gc_shared(snap.id)
        # history
        hist = collect(self.root, since_days=self.history_days) if mode == "full" or not base else self._reuse_history(base)
        self._apply_history(snap.id, hist, set(files))
        # scores and blind spots
        snap.file_hashes = hashes
        snap.tiers = self._tiers(snap.id, files, analyses, base)
        parse_errors = [e for fa in analyses for e in fa.parse_errors] + (self._carried(base, "parse_errors", to_analyze) if incremental else [])
        dynamic = [f"{fa.path}:{d}" for fa in analyses for d in fa.dynamic] + (self._carried(base, "dynamic", to_analyze) if incremental else [])
        rstats = res.stats if not incremental else self._merge_stats(base, res.stats, to_analyze)
        snap.stats = {**self.store.counts(snap.id), "files": len(files), "analyzed": len(to_analyze), "resolution_" + "total": sum(rstats.values()),
                      **{f"resolution_{k}": v for k, v in rstats.items()}, **{f"skipped_{k.split(':')[1]}": v for k, v in skipped.items()},
                      "history_commits": hist.commits, "duration_ms": int((time.time() - t0) * 1000)}
        snap.blind_spots = self._blind_spots(snap, parse_errors, dynamic, skipped, hist)
        snap.scores = self._scores(snap, rstats)
        snap.scores.snapshot_fresh = (git_sha(self.root) or "nogit") == sha
        snap.stats["mode"] = 1 if mode == "incremental" else 0
        snap.stats["dirty"] = 1 if git_dirty(self.root) else 0
        self.store.save_snapshot(snap)
        self.progress(f"{mode} index done in {snap.stats['duration_ms']} ms")
        return snap

    # -- helpers ---------------------------------------------------------------------------------
    def _importers(self, snapshot_id: str, changed: set[str]) -> set[str]:
        """Files whose module imports a module defined in a changed file (bounded neighbourhood)."""
        changed_mods = {n.id for rel in changed for n in self.store.nodes(snapshot_id, type=NodeType.MODULE, path=rel)}
        out: set[str] = set()
        for e in self.store.edges(snapshot_id, type=EdgeType.IMPORTS):
            if e.dst in changed_mods and e.path and e.path not in changed:
                out.add(e.path)
        for e in self.store.edges(snapshot_id, type=EdgeType.CALLS):
            if e.path and e.path not in changed:
                dst = self.store.node(snapshot_id, e.dst)
                if dst and dst.path in changed:
                    out.add(e.path)
        return out

    def _ensure_boundaries(self, snapshot_id: str) -> None:
        for e in self.store.edges(snapshot_id, type=EdgeType.SCOPED_BY):
            if self.store.node(snapshot_id, e.dst) is None:
                name = e.dst.split(":", 1)[1]
                self.store.add_nodes(snapshot_id, [Node(id=e.dst, type=NodeType.BOUNDARY, name=name,
                                                        attrs={"kind": name, "description": f"{name} boundary (derived)"})])

    def _gc_shared(self, snapshot_id: str) -> None:
        """Shared nodes (tables, flags, packages, boundaries) have no owning file; drop them when unreferenced."""
        referenced = {e.dst for e in self.store.edges(snapshot_id)} | {e.src for e in self.store.edges(snapshot_id)}
        for t in SHARED_TYPES:
            for n in self.store.nodes(snapshot_id, type=t):
                if n.id not in referenced:
                    self.store.conn.execute("DELETE FROM nodes WHERE snapshot_id = ? AND id = ?", (snapshot_id, n.id))
        self.store.conn.commit()
        self.store.prune_dangling(snapshot_id)

    def _reuse_history(self, base: Snapshot) -> History:
        h = History(available=bool(base.stats.get("history_commits")), commits=int(base.stats.get("history_commits", 0)))
        return h

    def _apply_history(self, snapshot_id: str, hist: History, files: set[str]) -> None:
        if not hist.available or not hist.churn:
            return
        updates = []
        for n in self.store.nodes(snapshot_id, type=NodeType.FILE):
            if n.path in hist.churn:
                n.attrs.update({"churn": hist.churn[n.path], "authors": hist.authors.get(n.path, 0), "last_changed": hist.last_changed.get(n.path, 0)})
                updates.append(n)
        self.store.add_nodes(snapshot_id, updates)
        edges = [Edge(src=f"file:{a}", dst=f"file:{b}", type=EdgeType.CO_CHANGES, path=None, confidence=min(1.0, c / 5),
                      provenance="static", attrs={"count": c})
                 for (a, b), c in hist.co_changes.items() if c >= 2 and a in files and b in files]
        self.store.add_edges(snapshot_id, edges)

    def _tiers(self, snapshot_id: str, files: list[str], analyses: list[FileAnalysis], base: Snapshot | None) -> dict[str, int]:
        tiers = dict(base.tiers) if base else {}
        for fa in analyses:
            tiers[fa.path] = fa.tier
        return {f: tiers.get(f, 3) for f in files}

    def _carried(self, base: Snapshot | None, kind: str, reanalyzed: list[str]) -> list[str]:
        if base is None:
            return []
        out = []
        for b in base.blind_spots:
            if b.kind == ("parse_error" if kind == "parse_errors" else "dynamic_dispatch") and b.path and b.path not in reanalyzed:
                out.append(f"{b.path}:{b.detail}" if kind == "dynamic" else b.detail)
        return out

    def _merge_stats(self, base: Snapshot | None, fresh, reanalyzed: list[str]):
        # Honest approximation: resolution counts for untouched files are not re-derivable per file, so we keep
        # the base snapshot's totals and add the fresh ones. Full re-index gives exact figures.
        from collections import Counter

        merged = Counter(fresh)
        if base:
            for k, v in base.stats.items():
                if k.startswith("resolution_") and k != "resolution_total":
                    merged[k.removeprefix("resolution_")] += int(v)
        return merged

    def _blind_spots(self, snap: Snapshot, parse_errors: list[str], dynamic: list[str], skipped: dict[str, int], hist: History) -> list[BlindSpot]:
        bs: list[BlindSpot] = []
        tier_counts: dict[int, int] = {}
        langs_t2: dict[str, int] = {}
        for rel, t in snap.tiers.items():
            tier_counts[t] = tier_counts.get(t, 0) + 1
            if t == 2:
                lang = detect(self.root / rel)
                langs_t2[lang] = langs_t2.get(lang, 0) + 1
        for lang, n in sorted(langs_t2.items()):
            bs.append(BlindSpot(kind="tier2_language", detail=f"{lang}: parsed without reference resolution; impact defaults conservative", count=n))
        t3_code = [rel for rel, t in snap.tiers.items() if t == 3 and detect(self.root / rel) not in TEXT_LANGS]
        if t3_code:
            bs.append(BlindSpot(kind="unsupported_language", detail=f"{len(t3_code)} code files analyzed as text only", count=len(t3_code)))
        for e in parse_errors:
            bs.append(BlindSpot(kind="parse_error", path=e.split(":")[0], detail=e))
        for d in dynamic:
            path, _, detail = d.partition(":")
            bs.append(BlindSpot(kind="dynamic_dispatch", path=path, detail=detail.strip()))
        for k, n in skipped.items():
            bs.append(BlindSpot(kind=f"skipped_{k.split(':')[1]}", detail=f"{n} files skipped ({k.split(':')[1]})", count=n))
        if not hist.available:
            bs.append(BlindSpot(kind="no_history", detail="not a git repository: churn and co-change signals unavailable"))
        cov_edges = [e for e in self.store.edges(snap.id, type=EdgeType.COVERS) if e.provenance == "coverage"]
        if not cov_edges:
            bs.append(BlindSpot(kind="no_coverage", detail="no coverage import: test-to-code mapping is static only (qa product coverage --import)"))
        bs.append(BlindSpot(kind="no_runtime_traces", detail="no runtime traces supplied: cross-service and dynamic edges unobserved"))
        unmatched = int(snap.stats.get("resolution_http_unmatched", 0))
        if unmatched:
            bs.append(BlindSpot(kind="http_unmatched", detail=f"{unmatched} client HTTP calls matched no known endpoint", count=unmatched))
        return bs

    def _scores(self, snap: Snapshot, rstats) -> ConfidenceScores:
        # knowledge completeness: tier-weighted share of code files (text/config excluded)
        w_total = w_done = 0.0
        for rel, t in snap.tiers.items():
            if detect(self.root / rel) in TEXT_LANGS:
                continue
            w_total += 1
            w_done += {1: 1.0, 2: 0.5, 3: 0.0}[t]
        parse_err = sum(1 for b in snap.blind_spots if b.kind == "parse_error")
        completeness = (w_done / w_total if w_total else 0.0) * (1 - min(0.5, parse_err / max(1, w_total)))
        resolved = sum(v for k, v in rstats.items() if k.startswith("resolved")) + rstats.get("http_matched", 0)
        total = resolved + rstats.get("unresolved", 0) + rstats.get("unresolved_dynamic_receiver", 0) + rstats.get("http_unmatched", 0) \
            + rstats.get("tier2_unresolved", 0)
        resolution = resolved / total if total else 0.0
        tests = self.store.nodes(snap.id, type=NodeType.TEST)
        covered_tests = {e.src for e in self.store.edges(snap.id, type=EdgeType.COVERS)}
        mapping = len([t for t in tests if t.id in covered_tests]) / len(tests) if tests else 0.0
        impact = self._impact_agreement(snap.id)
        return ConfidenceScores(knowledge_completeness=round(completeness, 3), dependency_resolution=round(resolution, 3),
                                test_mapping=round(mapping, 3), impact_detection=round(impact, 3), recommendation=0.0)

    def _impact_agreement(self, snapshot_id: str) -> float:
        """Agreement between static COVERS reach and coverage-derived COVERS (0 when no coverage imported)."""
        cov: dict[str, set[str]] = {}
        static: dict[str, set[str]] = {}
        for e in self.store.edges(snapshot_id, type=EdgeType.COVERS):
            (cov if e.provenance == "coverage" else static).setdefault(e.src, set()).add(e.dst)
        if not cov:
            return 0.0
        out, _inc = self.store.adjacency(snapshot_id, {EdgeType.CALLS, EdgeType.ROUTES_TO})
        scores = []
        for test, covered in cov.items():
            reach = set()
            frontier = list(static.get(test, set()))
            seen = set()
            while frontier:
                x = frontier.pop()
                if x in seen:
                    continue
                seen.add(x); reach.add(x)
                frontier.extend(e.dst for e in out.get(x, []))
            scores.append(len(covered & reach) / len(covered))
        return sum(scores) / len(scores) if scores else 0.0
