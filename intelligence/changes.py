"""Change-set extraction: git diff -> changed files, hunks, symbols (via snapshots), change kinds, dependency and
contract changes. Also builds synthetic change sets for feature documents and patch workflows."""
from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

from qa_core.schemas.planning import ChangedFile, ChangedSymbol, ChangeSet, ContractChange, DependencyChange

from .analyzers.base import TEXT_LANGS, detect
from .analyzers.text import CI_HINTS, INFRA_HINTS
from .graph.model import EdgeType, NodeType, Snapshot
from .graph.store import GraphStore
from .indexer import Indexer

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
MANIFESTS = ("pyproject.toml", "requirements.txt", "requirements.in", "package.json", "go.mod", "Cargo.toml", "pom.xml", "build.gradle",
             "Gemfile", "composer.json")
LOCKFILES = ("uv.lock", "poetry.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "go.sum", "Cargo.lock", "Gemfile.lock")
AUTH_WORDS = re.compile(r"(auth|session|token|login|password|role|permission|jwt|oauth|sso|mfa)", re.IGNORECASE)
CACHE_WORDS = re.compile(r"(cache|redis|memcache|ttl)", re.IGNORECASE)
JOB_WORDS = re.compile(r"(worker|job|task|cron|queue|celery|scheduler|consumer|webhook)", re.IGNORECASE)
OBS_WORDS = re.compile(r"(logger|logging|metric|tracer|tracing|span|otel|opentelemetry|prometheus|request_id|x-request-id|observab|telemetry)", re.IGNORECASE)
UI_EXT = (".tsx", ".jsx", ".vue", ".svelte", ".css", ".scss", ".html")


def _git(root: Path, *args: str, check: bool = True) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=check, timeout=120).stdout


def parse_diff(diff: str) -> list[ChangedFile]:
    files: list[ChangedFile] = []
    cur: ChangedFile | None = None
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            m = re.match(r"diff --git a/(.*) b/(.*)$", line)
            path = m.group(2) if m else line.split()[-1][2:]
            cur = ChangedFile(path=path, status="modified")
            files.append(cur)
        elif cur is None:
            continue
        elif line.startswith("new file mode"):
            cur.status = "added"
        elif line.startswith("deleted file mode"):
            cur.status = "deleted"
        elif line.startswith("rename to "):
            cur.status = "renamed"
        elif line.startswith("@@"):
            m = _HUNK.match(line)
            if m:
                start, count = int(m.group(3)), int(m.group(4) or 1)
                cur.hunks.append((start, max(start, start + count - 1)))
        elif line.startswith("+") and not line.startswith("+++"):
            cur.additions += 1
            if len(cur.text_changed) < 400:
                cur.text_changed.append(line)
        elif line.startswith("-") and not line.startswith("---"):
            cur.deletions += 1
            if len(cur.text_changed) < 400:
                cur.text_changed.append(line)
    return files


def _flag_changed(name: str, added: str, removed: str) -> bool:
    """A flag is changed when its definition entry differs between the removed and added text (not merely re-emitted)."""
    pat = re.compile(rf"""["']{re.escape(name)}["']\s*[:=]\s*([^,}}\n]+)""")
    a, r = [m.strip() for m in pat.findall(added)], [m.strip() for m in pat.findall(removed)]
    if a or r:
        return a != r
    return (re.search(rf"\b{re.escape(name)}\b", added) is not None) != (re.search(rf"\b{re.escape(name)}\b", removed) is not None)


def _overlaps(span: tuple[int, int] | None, hunks: list[tuple[int, int]]) -> bool:
    if not span:
        return False
    a, b = span
    return any(not (h2 < a or h1 > b) for h1, h2 in hunks)


def _dep_versions(text: str, manifest: str) -> dict[str, str]:
    deps: dict[str, str] = {}
    if manifest.endswith("package.json"):
        import json

        try:
            doc = json.loads(text)
        except ValueError:
            return deps
        for k in ("dependencies", "devDependencies", "peerDependencies"):
            deps.update({n: str(v) for n, v in (doc.get(k) or {}).items()})
        return deps
    for m in re.finditer(r"[\"']?([A-Za-z0-9_.\-\[\]]+)\s*([<>=!~^]+\s*[0-9][^\"',\s]*)?[\"']?", text):
        name, ver = m.group(1), m.group(2)
        if ver and not name.startswith(("python", "requires")):
            deps[name.split("[")[0].lower()] = ver.strip()
    return deps


def _major(v: str | None) -> str | None:
    if not v:
        return None
    m = re.search(r"(\d+)", v)
    return m.group(1) if m else None


def dependency_changes(root: Path, base: str | None, head: str | None, files: list[ChangedFile]) -> list[DependencyChange]:
    out: list[DependencyChange] = []
    for f in files:
        if Path(f.path).name not in MANIFESTS:
            continue
        try:
            new = _git(root, "show", f"{head or 'HEAD'}:{f.path}", check=False) if head else (root / f.path).read_text()
        except OSError:
            new = ""
        if not head:
            new = (root / f.path).read_text() if (root / f.path).exists() else ""
        old = _git(root, "show", f"{base}:{f.path}", check=False) if base else ""
        a, b = _dep_versions(old, f.path), _dep_versions(new, f.path)
        for name in sorted(set(a) | set(b)):
            if name not in a:
                out.append(DependencyChange(manifest=f.path, name=name, new=b[name], kind="added"))
            elif name not in b:
                out.append(DependencyChange(manifest=f.path, name=name, old=a[name], kind="removed"))
            elif a[name] != b[name]:
                out.append(DependencyChange(manifest=f.path, name=name, old=a[name], new=b[name], kind="bumped", major=_major(a[name]) != _major(b[name])))
    return out


def contract_changes(store: GraphStore, base: Snapshot | None, head: Snapshot, changed_paths: set[str]) -> list[ContractChange]:
    out: list[ContractChange] = []
    head_eps = {n.id: n for n in store.nodes(head.id, type=NodeType.ENDPOINT)}
    base_eps = {n.id: n for n in store.nodes(base.id, type=NodeType.ENDPOINT)} if base else {}
    consumers = {}
    for e in store.edges(head.id, type=EdgeType.CONSUMES):
        consumers.setdefault(e.dst, []).append(e.src)
    for eid, n in head_eps.items():
        if base and eid not in base_eps:
            out.append(ContractChange(endpoint_id=eid, kind="added", consumers=consumers.get(eid, [])))
            continue
        b = base_eps.get(eid)
        if b and b.attrs.get("response_model") != n.attrs.get("response_model"):
            out.append(ContractChange(endpoint_id=eid, kind="response_model_changed", detail=f"{b.attrs.get('response_model')} -> {n.attrs.get('response_model')}",
                                      consumers=consumers.get(eid, [])))
        if b and b.attrs.get("authenticated") != n.attrs.get("authenticated"):
            out.append(ContractChange(endpoint_id=eid, kind="auth_changed", detail=f"authenticated {b.attrs.get('authenticated')} -> {n.attrs.get('authenticated')}",
                                      consumers=consumers.get(eid, [])))
        # response model fields changed (model symbol in a changed file)
        rm = n.attrs.get("response_model")
        if rm and base:
            name = str(rm).replace("list[", "").rstrip("]").split(".")[-1]
            hs = [s for s in store.nodes(head.id, type=NodeType.SYMBOL) if s.name == name and s.attrs.get("kind") == "class"]
            bs = [s for s in store.nodes(base.id, type=NodeType.SYMBOL) if s.name == name and s.attrs.get("kind") == "class"]
            if hs and bs and hs[0].attrs.get("fields") != bs[0].attrs.get("fields") and (hs[0].path in changed_paths):
                out.append(ContractChange(endpoint_id=eid, kind="fields_changed", detail=f"{name}: {bs[0].attrs.get('fields')} -> {hs[0].attrs.get('fields')}",
                                          consumers=consumers.get(eid, [])))
    for eid in base_eps:
        if eid not in head_eps:
            out.append(ContractChange(endpoint_id=eid, kind="removed", consumers=consumers.get(eid, [])))
    # dedupe
    seen = set()
    uniq = []
    for c in out:
        k = (c.endpoint_id, c.kind)
        if k not in seen:
            seen.add(k); uniq.append(c)
    return uniq


def classify_kinds(files: list[ChangedFile], symbols: list[ChangedSymbol], deps: list[DependencyChange], contracts: list[ContractChange],
                   store: GraphStore, head: Snapshot) -> list[str]:
    kinds: set[str] = set()
    for f in files:
        low = f.path.lower()
        name = Path(f.path).name
        if any(h in low for h in CI_HINTS):
            kinds.add("ci")
        elif any(h in low for h in INFRA_HINTS):
            kinds.add("infra")
        if name in MANIFESTS or name in LOCKFILES:
            kinds.add("dependency")
        if name in LOCKFILES or name.lower() in ("dockerfile", "makefile") or low.endswith((".dockerfile",)):
            kinds.add("build")
        if low.endswith((".md", ".rst", ".txt")) or "/docs/" in f"/{low}":
            kinds.add("docs")
        lang = detect(Path(f.path))
        if lang in TEXT_LANGS and lang != "markdown" and "ci" not in kinds and "infra" not in kinds:
            kinds.add("config")
        if "migration" in low or "alembic" in low or low.endswith(".sql"):
            kinds.add("schema")
        if low.endswith(UI_EXT) or "/components/" in low or "/pages/" in low:
            kinds.add("ui")
        is_test = name.startswith("test_") or name.endswith(("_test.py", ".test.ts", ".spec.ts", ".test.tsx", ".spec.tsx", "_test.go"))
        if is_test:
            kinds.add("test")
        elif lang not in TEXT_LANGS:
            kinds.add("code")
        if AUTH_WORDS.search(name):
            kinds.add("auth")
        if CACHE_WORDS.search(name):
            kinds.add("cache")
        if JOB_WORDS.search(name):
            kinds.add("background_job")
    text = "\n".join(line[1:] for f in files for line in f.text_changed if not f.path.lower().endswith((".md", ".rst", ".txt")))
    for word_re, kind in ((AUTH_WORDS, "auth"), (CACHE_WORDS, "cache"), (JOB_WORDS, "background_job"), (OBS_WORDS, "observability")):
        if word_re.search(text) and ("code" in kinds or "config" in kinds or "test" in kinds):
            kinds.add(kind)
    for s in symbols:
        n = store.node(head.id, s.node_id)
        if n is None:
            continue
        if n.attrs.get("tenant_scoped"):
            kinds.add("tenant_boundary")
        if n.attrs.get("sensitive_fields") or n.attrs.get("sensitive_columns"):
            kinds.add("sensitive_data")
        if AUTH_WORDS.search(s.name) or AUTH_WORDS.search(str(n.attrs.get("module", ""))):
            kinds.add("auth")
        if any(e.type == EdgeType.GUARDED_BY for e in store.edges(head.id, src=s.node_id)):
            kinds.add("feature_flag")
        if any(e.type in (EdgeType.WRITES, EdgeType.READS) and "tenant" in str(e.attrs) for e in store.edges(head.id, src=s.node_id)):
            kinds.add("tenant_boundary")
        if CACHE_WORDS.search(s.name) or CACHE_WORDS.search(str(n.attrs.get("module", ""))):
            kinds.add("cache")
        if JOB_WORDS.search(str(n.attrs.get("module", ""))):
            kinds.add("background_job")
        if s.node_type == "endpoint":
            kinds.add("api_contract")
    if deps:
        kinds.add("dependency")
    if contracts:
        kinds.add("api_contract")
    return sorted(kinds)


class ChangeExtractor:
    def __init__(self, store: GraphStore, root: Path, product_id: str):
        self.store, self.root, self.product_id = store, root.resolve(), product_id

    def _snapshot_for_ref(self, ref: str) -> Snapshot:
        """Index `ref` in a temporary worktree (read-only) and return its snapshot."""
        sha = _git(self.root, "rev-parse", ref).strip()
        for s in self.store.list_snapshots(self.product_id):
            if s.sha == sha and s.analyzer_version and (s.branch.startswith("ref:") or not s.stats.get("dirty")):
                return s
        with tempfile.TemporaryDirectory(prefix="qa-base-") as tmp:
            wt = Path(tmp) / "wt"
            _git(self.root, "worktree", "add", "--detach", str(wt), sha)
            try:
                snap = Indexer(self.store, wt, self.product_id, branch=f"ref:{ref}", history_days=0).index()
            finally:
                _git(self.root, "worktree", "remove", "--force", str(wt), check=False)
        return snap

    def from_range(self, base_ref: str, head_ref: str | None = None, title: str = "", description: str = "",
                   head_snapshot: Snapshot | None = None) -> ChangeSet:
        """Compare base_ref with head_ref (default: working tree incl. uncommitted changes)."""
        base_snap = self._snapshot_for_ref(base_ref)
        if head_ref:
            head_snap = head_snapshot or self._snapshot_for_ref(head_ref)
            diff = _git(self.root, "diff", "--no-color", "-U0", f"{base_ref}..{head_ref}")
            head_sha = _git(self.root, "rev-parse", head_ref).strip()
        else:
            latest = self.store.latest_snapshot(self.product_id, None)
            head_snap = head_snapshot or Indexer(self.store, self.root, self.product_id).index(base=latest if latest and latest.sha != "nogit" else None)
            diff = _git(self.root, "diff", "--no-color", "-U0", base_ref)
            head_sha = head_snap.sha
        files = parse_diff(diff)
        return self._build(files, base_snap, head_snap, source="range", base_sha=base_snap.sha, head_sha=head_sha, title=title,
                           description=description, base_ref=base_ref, head_ref=head_ref)

    def _build(self, files: list[ChangedFile], base: Snapshot | None, head: Snapshot, *, source: str, base_sha: str | None, head_sha: str | None,
               title: str, description: str, base_ref: str | None = None, head_ref: str | None = None) -> ChangeSet:
        for f in files:
            f.lang = detect(Path(f.path))
            f.tier = head.tiers.get(f.path)
        changed_paths = {f.path for f in files}
        symbols: list[ChangedSymbol] = []
        for f in files:
            head_nodes = self.store.nodes(head.id, path=f.path) if f.status != "deleted" else []
            base_nodes = self.store.nodes(base.id, path=f.path) if base else []
            head_ids = {n.id for n in head_nodes}
            base_ids = {n.id for n in base_nodes}
            text = "\n".join(line[1:] for line in f.text_changed)
            added_text = "\n".join(line[1:] for line in f.text_changed if line.startswith("+"))
            removed_text = "\n".join(line[1:] for line in f.text_changed if line.startswith("-"))
            spanned_modified: set[str] = set()
            for n in head_nodes:
                if n.type in (NodeType.FILE, NodeType.MODULE):
                    continue
                if n.id not in base_ids:
                    symbols.append(ChangedSymbol(node_id=n.id, node_type=n.type.value, name=n.name, path=f.path, kind="added"))
                elif f.status == "added" or _overlaps(n.span, f.hunks):
                    spanned_modified.add(n.id)
                    symbols.append(ChangedSymbol(node_id=n.id, node_type=n.type.value, name=n.name, path=f.path, kind="modified",
                                                 lines_changed=sum(min(h2, (n.span or (0, 0))[1]) - max(h1, (n.span or (0, 0))[0]) + 1
                                                                   for h1, h2 in f.hunks if _overlaps(n.span, [(h1, h2)]))))
            # span-less nodes: an endpoint changed when its handler did; a flag/table when the changed text names it
            defined_here = {e.dst for n in head_nodes for e in self.store.edges(head.id, src=n.id, type=EdgeType.DEFINES)}
            extra = [self.store.node(head.id, d) for d in sorted(defined_here) if d not in head_ids]
            for n in head_nodes + [x for x in extra if x is not None]:
                if n.id in defined_here and n.id not in head_ids:
                    if not (base and self.store.node(base.id, n.id)):
                        symbols.append(ChangedSymbol(node_id=n.id, node_type=n.type.value, name=n.name, path=f.path, kind="added"))
                        continue
                elif n.span is not None or n.type in (NodeType.FILE, NodeType.MODULE, NodeType.TEST) or n.id not in base_ids:
                    continue
                if n.type == NodeType.ENDPOINT:
                    handlers = {e.dst for e in self.store.edges(head.id, src=n.id, type=EdgeType.ROUTES_TO)}
                    hit = bool(handlers & spanned_modified)
                elif n.type == NodeType.MIGRATION:
                    hit = True
                elif n.type == NodeType.FLAG:
                    hit = _flag_changed(n.name, added_text, removed_text)
                else:
                    hit = bool(n.name) and re.search(rf"\b{re.escape(n.name)}\b", text) is not None
                if hit:
                    symbols.append(ChangedSymbol(node_id=n.id, node_type=n.type.value, name=n.name, path=f.path, kind="modified"))
            for n in base_nodes:
                if n.type not in (NodeType.FILE, NodeType.MODULE) and n.id not in head_ids:
                    symbols.append(ChangedSymbol(node_id=n.id, node_type=n.type.value, name=n.name, path=f.path, kind="deleted"))
        deps = dependency_changes(self.root, base_ref if base_ref else None, head_ref, files) if source in ("range", "pr", "patch") else []
        contracts = contract_changes(self.store, base, head, changed_paths)
        kinds = classify_kinds(files, symbols, deps, contracts, self.store, head)
        head_flags = {n.name for n in self.store.nodes(head.id, type=NodeType.FLAG)}
        base_flags = {n.name for n in self.store.nodes(base.id, type=NodeType.FLAG)} if base else head_flags
        tables = sorted({e.dst.split(":", 1)[1] for s in symbols for e in self.store.edges(head.id, src=s.node_id)
                         if e.type in (EdgeType.READS, EdgeType.WRITES, EdgeType.DEFINES, EdgeType.MIGRATES)})
        migrations = sorted({n.id for f in files for n in self.store.nodes(head.id, path=f.path, type=NodeType.MIGRATION)})
        seeds = [s.node_id for s in symbols if s.kind != "deleted"] or [f"file:{f.path}" for f in files if f.status != "deleted"]
        named_flags = {s.node_id for s in symbols if s.node_type == "flag"}
        if named_flags:
            defining = {e.src for fl in named_flags for e in self.store.edges(head.id, dst=fl, type=EdgeType.DEFINES)}
            seeds = [s for s in seeds if s not in defining or s in named_flags]
        # deleted symbols: seed their base-side dependants via the base snapshot's callers (recorded as kinds)
        for s in symbols:
            if s.kind == "deleted" and base:
                for e in self.store.edges(base.id, dst=s.node_id):
                    if e.type in (EdgeType.CALLS, EdgeType.COVERS, EdgeType.IMPORTS) and self.store.node(head.id, e.src):
                        seeds.append(e.src)
        if head_flags - base_flags:
            kinds = sorted(set(kinds) | {"feature_flag"})
        cs = ChangeSet(product_id=self.product_id, source=source, title=title, description=description, base_sha=base_sha, head_sha=head_sha,
                       base_snapshot_id=base.id if base else None, head_snapshot_id=head.id, files=files, symbols=symbols, change_kinds=kinds,
                       dependency_changes=deps, contract_changes=contracts, flags_added=sorted(head_flags - base_flags),
                       flags_removed=sorted(base_flags - head_flags), tables_touched=tables, migrations=migrations, seeds=sorted(set(seeds)),
                       stats={"files": len(files), "symbols": len(symbols), "additions": sum(f.additions for f in files),
                              "deletions": sum(f.deletions for f in files)})
        return cs

    def from_nodes(self, seeds: list[str], head: Snapshot, *, source: str, title: str, description: str = "", kinds: list[str] | None = None) -> ChangeSet:
        """Synthetic change set (feature documents): seeds come from requirement-to-graph mapping."""
        symbols = []
        for sid in seeds:
            n = self.store.node(head.id, sid)
            if n:
                symbols.append(ChangedSymbol(node_id=n.id, node_type=n.type.value, name=n.name, path=n.path or "", kind="modified"))
        files = [ChangedFile(path=p, status="modified", lang=detect(Path(p)), tier=head.tiers.get(p)) for p in sorted({s.path for s in symbols if s.path})]
        auto_kinds = classify_kinds(files, symbols, [], [], self.store, head)
        return ChangeSet(product_id=self.product_id, source=source, title=title, description=description, head_snapshot_id=head.id, head_sha=head.sha,
                         files=files, symbols=symbols, change_kinds=sorted(set(auto_kinds) | set(kinds or [])), seeds=sorted(set(seeds)),
                         stats={"files": len(files), "symbols": len(symbols)})
