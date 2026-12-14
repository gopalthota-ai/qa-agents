"""Cross-file reference resolution. Produces CALLS / IMPORTS / DEPENDS_ON / COVERS / CONSUMES edges and
resolution statistics that feed the dependency-resolution confidence score (plan §3.3)."""
from __future__ import annotations

import posixpath
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from intelligence.analyzers.base import FileAnalysis, HttpRef, Ref
from intelligence.graph.model import Edge, EdgeType, Node, NodeType
from qa_core.schemas.common import Provenance

STDLIB = set(sys.stdlib_module_names) | {"__future__"}
TS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")


@dataclass
class GlobalIndex:
    modules: dict[str, str] = field(default_factory=dict)          # python dotted / ts path -> module id
    module_attrs: dict[str, dict] = field(default_factory=dict)    # module id -> {imports, exports, path, lang}
    symbols: dict[str, Node] = field(default_factory=dict)         # symbol/component/test id -> node
    by_qualname: dict[str, str] = field(default_factory=dict)      # python "app.db.get_db" -> id
    endpoints: dict[tuple[str, str], str] = field(default_factory=dict)  # (METHOD, pattern) -> endpoint id
    fixtures: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))

    def add_node(self, n: Node) -> None:
        if n.type == NodeType.MODULE:
            self.modules[n.name] = n.id
            self.module_attrs.setdefault(n.id, {}).update({"path": n.path, "lang": n.lang, **{k: v for k, v in n.attrs.items()
                                                                                               if k in ("imports", "exports", "local_defs")}})
        elif n.type in (NodeType.SYMBOL, NodeType.COMPONENT, NodeType.TEST):
            self.symbols[n.id] = n
            if n.lang == "python" and n.type != NodeType.TEST:
                self.by_qualname[n.id.split(":", 1)[1]] = n.id
                if n.attrs.get("is_fixture"):
                    self.fixtures[n.name].append(n.id)
        elif n.type == NodeType.ENDPOINT:
            self.endpoints[(n.attrs.get("method", ""), n.attrs.get("pattern", n.name.split(" ", 1)[-1]))] = n.id

    def add_analysis(self, fa: FileAnalysis) -> None:
        for n in fa.nodes:
            self.add_node(n)
        if fa.module_id:
            self.module_attrs.setdefault(fa.module_id, {}).update({"imports": fa.imports, "exports": fa.exports, "path": fa.path, "lang": fa.lang,
                                                                   "local_defs": fa.exports})


@dataclass
class Resolution:
    edges: list[Edge] = field(default_factory=list)
    nodes: list[Node] = field(default_factory=list)   # package nodes
    stats: Counter = field(default_factory=Counter)
    unresolved: list[tuple[str, str]] = field(default_factory=list)   # (src, dotted)


def _top(dotted: str) -> str:
    return dotted.split(".")[0]


class Resolver:
    def __init__(self, index: GlobalIndex, repo_py_tops: set[str]):
        self.ix = index
        self.py_tops = repo_py_tops
        self.res = Resolution()

    # -- entry -----------------------------------------------------------------------------------
    def resolve(self, analyses: list[FileAnalysis]) -> Resolution:
        self._canonicalize_imports(analyses)
        for fa in analyses:
            for ref in fa.refs:
                if fa.lang == "python":
                    self._py_ref(fa, ref)
                elif fa.lang in ("typescript", "tsx", "javascript"):
                    self._ts_ref(fa, ref)
                else:
                    self.res.stats["tier2_unresolved"] += 1
            for h in fa.http_refs:
                self._http(fa, h)
        return self.res

    # -- python source roots ----------------------------------------------------------------------
    def _canonicalize_imports(self, analyses: list[FileAnalysis]) -> None:
        """Map imports written against a source root to repo-relative module names.

        A backend in `backend/` imports `app.services.x`; the module is indexed as `backend.app.services.x`. When an
        import's top-level name is not a repo top-level package but is a package under exactly one directory prefix
        (ties broken by the importer's own prefix), the import is rewritten to that module. Otherwise it is left as is."""
        roots: dict[str, set[str]] = defaultdict(set)
        for name, mid in self.ix.modules.items():
            if self.ix.module_attrs.get(mid, {}).get("lang") != "python":
                continue
            parts = name.split(".")
            for i in range(1, len(parts)):
                roots[parts[i]].add(".".join(parts[:i]))
        if not roots:
            return

        def canon(dotted: str, importer: str) -> str:
            top = dotted.split(".")[0]
            if not top or top in self.py_tops or top not in roots:
                return dotted
            cands = sorted(roots[top])
            if len(cands) > 1:
                exact = [c for c in cands if self._py_module_for(f"{c}.{dotted}") not in (None, self.ix.modules.get(c))
                         and (self.ix.modules.get(f"{c}.{top}") or any(m.startswith(f"{c}.{top}.") for m in self.ix.modules))]
                cands = exact if exact else cands
            if len(cands) > 1:
                own = [c for c in cands if importer == c or importer.startswith(c + ".")]
                cands = [max(own, key=len)] if own else cands
            return f"{cands[0]}.{dotted}" if len(cands) == 1 else dotted

        fresh = {fa.module_id for fa in analyses}
        for fa in analyses:
            if fa.lang != "python" or not fa.module_id:
                continue
            importer = fa.module_id.split(":", 1)[1]
            fa.imports = {k: canon(v, importer) for k, v in fa.imports.items()}
            self.ix.module_attrs.setdefault(fa.module_id, {})["imports"] = fa.imports
            for ref in fa.refs:
                if ref.kind == "import":
                    ref.parts = canon(".".join(ref.parts), importer).split(".")
        for mid, attrs in self.ix.module_attrs.items():   # stored modules (incremental indexing)
            if mid not in fresh and attrs.get("lang") == "python" and attrs.get("imports"):
                importer = mid.split(":", 1)[1]
                attrs["imports"] = {k: canon(v, importer) for k, v in attrs["imports"].items()}

    def _edge(self, src: str, dst: str, et: EdgeType, path: str, conf: float, **attrs) -> None:
        if src == dst:
            return
        if et == EdgeType.CALLS and src.startswith("test:") and not attrs.get("fixture"):
            et, conf = EdgeType.COVERS, min(conf, 0.7)
        self.res.edges.append(Edge(src=src, dst=dst, type=et, path=path, confidence=conf, provenance=Provenance.STATIC, attrs=attrs))

    def _package(self, name: str, module_id: str, path: str) -> None:
        pid = f"package:{name}"
        self.res.nodes.append(Node(id=pid, type=NodeType.PACKAGE, name=name))
        self._edge(module_id, pid, EdgeType.DEPENDS_ON, path, 1.0)

    # -- python ----------------------------------------------------------------------------------
    def _py_module_for(self, dotted: str) -> str | None:
        parts = dotted.split(".")
        for i in range(len(parts), 0, -1):
            mid = self.ix.modules.get(".".join(parts[:i]))
            if mid:
                return mid
        return None

    def _py_ref(self, fa: FileAnalysis, ref: Ref) -> None:
        mod = fa.module_id or ""
        mod_name = mod.split(":", 1)[1]
        if ref.kind == "import":
            dotted = ".".join(ref.parts)
            top = _top(dotted)
            if top in self.py_tops:
                target = self._py_module_for(dotted)
                if target and target != mod:
                    self._edge(mod, target, EdgeType.IMPORTS, fa.path, 1.0)
                self.res.stats["resolved_internal"] += 1
            elif top in STDLIB:
                self.res.stats["resolved_stdlib"] += 1
            else:
                self._package(top, mod, fa.path)
                self.res.stats["resolved_external"] += 1
            return
        if ref.kind == "name":
            target = self._py_walk(mod_name, fa.imports, ref.parts, conf=0.5)
            if target and target[0] == "internal":
                self._edge(ref.src, target[1], EdgeType.COVERS, fa.path, 0.5, name_ref=True)
            return
        if ref.kind == "type":
            target = self._py_walk(mod_name, fa.imports, ref.parts, conf=0.8)
            if target and target[0] == "internal":
                self._edge(ref.src, target[1], EdgeType.CALLS, fa.path, 0.8, type_ref=True)
                self.res.stats["resolved_internal"] += 1
            elif target:
                self.res.stats["resolved_external" if target[0] == "external" else "resolved_stdlib"] += 1
            return
        if ref.kind == "fixture":
            name = ref.parts[0]
            cands = self.ix.fixtures.get(name, [])
            if not cands:
                if name in ("request", "tmp_path", "monkeypatch", "capsys", "caplog", "mocker", "tmp_path_factory"):
                    self.res.stats["resolved_external"] += 1
                else:
                    self.res.stats["unresolved"] += 1
                    self.res.unresolved.append((ref.src, f"fixture:{name}"))
                return
            # nearest conftest wins: same dir, then ancestors, then anything
            src_dir = Path(fa.path).parent
            best = None
            for c in cands:
                n = self.ix.symbols[c]
                cdir = Path(n.path or "").parent
                if (cdir == src_dir or str(src_dir).startswith(str(cdir))) and (
                        best is None or len(str(cdir)) > len(str(Path(self.ix.symbols[best].path or "").parent))):
                    best = c
            best = best or cands[0]
            self._edge(ref.src, best, EdgeType.CALLS, fa.path, 0.85, fixture=True)
            self.res.stats["resolved_internal"] += 1
            return
        # call-like
        parts = list(ref.parts)
        if ref.kind == "self":
            qual = f"{mod_name}." + ".".join(parts)
            if (sid := self.ix.by_qualname.get(qual)) or (sid := self.ix.by_qualname.get(f"{mod_name}.{parts[0]}.{parts[-1]}")):
                self._edge(ref.src, sid, EdgeType.CALLS, fa.path, 0.9)
                self.res.stats["resolved_internal"] += 1
            else:
                self.res.stats["unresolved"] += 1
                self.res.unresolved.append((ref.src, qual))
            return
        target = self._py_walk(mod_name, fa.imports, parts, conf=0.9)
        if target is None:
            if ref.kind == "local_method":
                self.res.stats["unresolved_dynamic_receiver"] += 1
            else:
                self.res.stats["unresolved"] += 1
            self.res.unresolved.append((ref.src, ".".join(parts)))
            return
        kind, value, conf = target
        if kind == "internal":
            self._edge(ref.src, value, EdgeType.CALLS, fa.path, conf)
            self.res.stats["resolved_internal"] += 1
        elif kind == "external":
            self.res.stats["resolved_external"] += 1
        else:
            self.res.stats["resolved_stdlib"] += 1

    def _py_walk(self, mod_name: str, imports: dict[str, str], parts: list[str], conf: float) -> tuple[str, str, float] | None:
        """Resolve dotted parts (with '()' call markers and 'type:' origins) to an internal symbol or external package."""
        head = parts[0]
        is_type = head.startswith("type:")
        head_name = head.removeprefix("type:").rstrip("()")
        head_parts = head_name.split(".")
        rest = parts[1:]
        # resolve head to a dotted qualname or module
        if is_type:
            dotted = self._py_name_to_dotted(mod_name, imports, head_parts)
        else:
            dotted = self._py_name_to_dotted(mod_name, imports, head_parts)
        if dotted is None:
            return None
        top = _top(dotted)
        if top not in self.py_tops:
            return ("stdlib" if top in STDLIB else "external", dotted, conf)
        current = dotted
        called = head.endswith("()")
        for i, part in enumerate(rest):
            name = part.rstrip("()")
            if called or is_type:
                # method on the result of a call: use the return annotation to find the class
                sym = self.ix.symbols.get(self.ix.by_qualname.get(current, ""))
                cls_qual = None
                if sym is not None and sym.attrs.get("kind") == "class":
                    cls_qual = current
                elif sym is not None and sym.attrs.get("returns"):
                    ret = str(sym.attrs["returns"]).split("|")[0].strip().replace("Optional[", "").rstrip("]")
                    owner_mod = sym.attrs.get("module", mod_name)
                    owner_imports = self.ix.module_attrs.get(self.ix.modules.get(owner_mod, ""), {}).get("imports", {})
                    cls_qual = self._py_name_to_dotted(owner_mod, owner_imports, ret.split("."))
                    conf = min(conf, 0.75)
                if cls_qual is None or cls_qual not in self.ix.by_qualname and self.ix.modules.get(cls_qual) is None:
                    return None
                current = f"{cls_qual}.{name}"
                called = part.endswith("()")
                is_type = False
            else:
                current = f"{current}.{name}"
                called = part.endswith("()")
        if current in self.ix.by_qualname:
            return ("internal", self.ix.by_qualname[current], conf)
        if current in self.ix.modules:
            return ("internal", self.ix.modules[current], conf)
        # module attribute (constant) or unknown member of an internal module
        if self._py_module_for(current):
            return ("internal", self._py_module_for(current) or "", 0.6)
        return None

    def _py_name_to_dotted(self, mod_name: str, imports: dict[str, str], parts: list[str]) -> str | None:
        head = parts[0]
        if head in imports:
            return ".".join([imports[head], *parts[1:]])
        local = f"{mod_name}.{head}"
        if local in self.ix.by_qualname or local in self.ix.modules:
            return ".".join([local, *parts[1:]])
        if head in self.ix.modules:  # absolute module reference without import (rare)
            return ".".join(parts)
        if head in STDLIB:
            return ".".join(parts)
        return None

    # -- typescript ------------------------------------------------------------------------------
    def _ts_module_for(self, from_path: str, source: str) -> str | None:
        if not source.startswith("."):
            return None
        base = posixpath.normpath((Path(from_path).parent / source).as_posix())  # collapses ../ (pathlib does not)
        cands = [base, *[base + e for e in TS_EXTS], *[f"{base}/index{e}" for e in TS_EXTS]]
        for c in cands:
            key = str(Path(c).with_suffix("")) if Path(c).suffix in TS_EXTS else c
            key = key.removesuffix("/index")
            if key in self.ix.modules:
                return self.ix.modules[key]
        return None

    def _ts_ref(self, fa: FileAnalysis, ref: Ref) -> None:
        mod = fa.module_id or ""
        if ref.kind == "import":
            source = ref.parts[0]
            if source.startswith("."):
                target = self._ts_module_for(fa.path, source)
                if target:
                    self._edge(mod, target, EdgeType.IMPORTS, fa.path, 1.0)
                    self.res.stats["resolved_internal"] += 1
                else:
                    self.res.stats["unresolved"] += 1
                    self.res.unresolved.append((mod, source))
            else:
                pkg = "/".join(source.split("/")[:2]) if source.startswith("@") else source.split("/")[0]
                self._package(pkg, mod, fa.path)
                self.res.stats["resolved_external"] += 1
            return
        parts = list(ref.parts)
        head = parts[0].rstrip("()")
        if ref.kind == "name":
            sid = fa.exports.get(head) or self.ix.symbols.get(f"symbol:{fa.path}:{head}", None)
            sid = sid.id if hasattr(sid, "id") else sid
            if sid is None and head in fa.imports:
                source, name = fa.imports[head].split("#", 1)
                target = self._ts_module_for(fa.path, source) if source.startswith(".") else None
                sid = self.ix.module_attrs.get(target or "", {}).get("exports", {}).get(name if name not in ("default", "*") else head)
            if sid:
                self._edge(ref.src, sid, EdgeType.CALLS, fa.path, 0.6, name_ref=True)
            return
        if ref.kind == "self":
            cls = ref.src.split(":")[-1].split(".")[0]
            sid = f"symbol:{fa.path}:{cls}.{parts[1].rstrip('()')}" if len(parts) > 1 else None
            if sid and sid in self.ix.symbols:
                self._edge(ref.src, sid, EdgeType.CALLS, fa.path, 0.9)
                self.res.stats["resolved_internal"] += 1
            else:
                self.res.stats["unresolved"] += 1
            return
        if head in fa.exports or f"symbol:{fa.path}:{head}" in self.ix.symbols or f"component:{fa.path}:{head}" in self.ix.symbols:
            sid = fa.exports.get(head) or (f"symbol:{fa.path}:{head}" if f"symbol:{fa.path}:{head}" in self.ix.symbols else f"component:{fa.path}:{head}")
            self._edge(ref.src, sid, EdgeType.CALLS, fa.path, 0.9)
            self.res.stats["resolved_internal"] += 1
            return
        if head in fa.imports:
            source, name = fa.imports[head].split("#", 1)
            if not source.startswith("."):
                self.res.stats["resolved_external"] += 1
                return
            target = self._ts_module_for(fa.path, source)
            exports = self.ix.module_attrs.get(target or "", {}).get("exports", {})
            want = name if name not in ("default", "*") else (parts[1].rstrip("()") if len(parts) > 1 else None)
            if want and want in exports:
                self._edge(ref.src, exports[want], EdgeType.CALLS, fa.path, 0.9)
                self.res.stats["resolved_internal"] += 1
            elif target:
                self._edge(ref.src, target, EdgeType.CALLS, fa.path, 0.6)
                self.res.stats["resolved_internal"] += 1
            else:
                self.res.stats["unresolved"] += 1
                self.res.unresolved.append((ref.src, ".".join(parts)))
            return
        if head in ("console", "JSON", "Math", "Object", "Array", "Promise", "Number", "String", "Date", "window", "document",
                    "fetch", "setTimeout", "parseInt", "parseFloat", "Error", "Map", "Set", "Boolean", "expect", "require"):
            self.res.stats["resolved_stdlib"] += 1
            return
        self.res.stats["unresolved_dynamic_receiver" if ref.kind == "local_method" else "unresolved"] += 1
        self.res.unresolved.append((ref.src, ".".join(parts)))

    # -- http ------------------------------------------------------------------------------------
    def _http(self, fa: FileAnalysis, h: HttpRef) -> None:
        target = http_target(h.path_pattern)
        if target is None:          # not a URL path (e.g. dict.get("timestamp")): not an HTTP call
            self.res.stats["http_not_path"] += 1
            return
        if target.startswith("external:"):  # a third-party host: a dependency call, never one of this product's endpoints
            self.res.stats["resolved_http_external"] += 1
            return
        h = HttpRef(src=h.src, method=h.method, path_pattern=target, line=h.line)
        eid = self.ix.endpoints.get((h.method, h.path_pattern.rstrip("/") or "/"))
        if eid is None:
            # tolerate trailing placeholder differences: /orders/{}/transition/paid vs /orders/{}/transition/{}
            for (m, pat), cand in self.ix.endpoints.items():
                if m == h.method and _pattern_match(pat, h.path_pattern):
                    eid = cand
                    break
        if eid is None:
            self.res.stats["http_unmatched"] += 1
            self.res.unresolved.append((h.src, f"{h.method} {h.path_pattern}"))
            return
        et = EdgeType.COVERS if h.src.startswith("test:") else EdgeType.CONSUMES
        self._edge(h.src, eid, et, fa.path, 0.85, http=True)
        self.res.stats["http_matched"] += 1


LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "{}", "testserver", "test"}


def http_target(pattern: str) -> str | None:
    """Classify a client call's URL pattern: an internal path ('/api/x'), 'external:<host>', or None (not a URL)."""
    p = pattern.strip()
    if "://" in p:
        rest = p.split("://", 1)[1]
        host, _, path = rest.partition("/")
        if host.split(":")[0].lower() in LOCAL_HOSTS:
            return "/" + path
        return f"external:{host.lower()}"
    while p.startswith("{}"):   # `${API_BASE}/api/x` -> '/api/x'
        p = p[2:]
    return p if p.startswith("/") else None


def _pattern_match(endpoint_pattern: str, call_pattern: str) -> bool:
    a, b = endpoint_pattern.strip("/").split("/"), call_pattern.strip("/").split("/")
    if len(a) != len(b):
        return False
    return all(x == y or x == "{}" or y == "{}" for x, y in zip(a, b, strict=True))
