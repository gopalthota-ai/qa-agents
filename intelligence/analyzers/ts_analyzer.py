"""Tier 1 TypeScript/JavaScript analyzer on tree-sitter: symbols, imports/exports, calls, HTTP consumers,
server routes (express-style), tests (vitest/jest/playwright) and React components."""
from __future__ import annotations

import functools
import posixpath
import re
from pathlib import Path

from intelligence.graph.model import Edge, EdgeType, Node, NodeType
from qa_core.schemas.common import Provenance

from .base import FileAnalysis, HttpRef, Ref
from .sqltext import looks_like_sql, mentions_tenant, tables_in

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}
TEST_FILE = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$|(^|/)(__tests__|e2e|tests?)/")
_parsers: dict[str, object] = {}


def _parser(lang: str):
    if lang not in _parsers:
        import tree_sitter
        import tree_sitter_language_pack as tslp

        _parsers[lang] = tree_sitter.Parser(tslp.get_language(lang))
    return _parsers[lang]


def module_id_for(rel: str) -> str:
    p = Path(rel)
    stem = p.with_suffix("")
    if stem.name == "index":
        stem = stem.parent
    return f"module:{stem.as_posix()}"


def _text(node, src: bytes) -> str:
    return src[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _child(node, field: str):
    return node.child_by_field_name(field)


AUTH_MW = re.compile(r"(auth|login|session|requireuser|ensureloggedin|jwt|passport|bearer|verifytoken)", re.IGNORECASE)
TENANT_MW = re.compile(r"(tenant|organi[sz]ation|orgscope|workspace|accountscope)", re.IGNORECASE)
ROLE_MW = re.compile(r"(role|authori[sz]e|permit|can|allow)", re.IGNORECASE)
TENANT_BOUNDARY, AUTH_BOUNDARY = "boundary:tenant", "boundary:auth"
FLAG_FUNCS = {"isEnabled", "isFeatureEnabled", "featureEnabled", "flagEnabled", "useFlag", "useFeatureFlag", "getFlag", "variation", "isActive"}
OUTBOUND = {"fetch", "axios", "got", "ky", "undici", "request"}
WRAPPER_FN = re.compile(r"^[A-Za-z_$]*(Fetch|Request|fetch|request)[A-Za-z_$]*$")
ENV_READ = re.compile(r"process\.env\.([A-Z][A-Z0-9_]*)|process\.env\[['\"]([A-Z][A-Z0-9_]*)['\"]\]")
ENV_URL = re.compile(r"_(SERVICE_)?(URL|URI|HOST|HOSTNAME|ENDPOINT|BASE_URL|ADDR|ADDRESS|DSN)$")
LLM_ENV = re.compile(r"(LLM|OPENAI|ANTHROPIC|OLLAMA|GEMINI|MISTRAL|COHERE|BEDROCK|VERTEX|AZURE_AI|INFERENCE|CHAT_?MODEL|EMBEDDING)", re.IGNORECASE)
TEST_HTTP_RECEIVERS = ("request", "api", "client", "http", "supertest", "agent")


def _placeholders(s: str) -> str:
    """Replace each balanced `${...}` (which may hold nested templates and braces) with `{}`."""
    out, i = [], 0
    while i < len(s):
        if s.startswith("${", i):
            depth, j = 1, i + 2
            while j < len(s) and depth:
                depth += {"{": 1, "}": -1}.get(s[j], 0)
                j += 1
            out.append("{}")
            i = j
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def _path_pattern(raw: str) -> str:
    s = _placeholders(raw.strip("`'\""))
    s = re.sub(r"^\{\}(?=/)", "", s)               # strip `${this.baseUrl}` prefix; absolute hosts are kept for the resolver
    s = re.sub(r"(?<=/):[A-Za-z_]+", "{}", s)      # express-style :id
    s = s.split("?")[0]
    s = re.sub(r"(?<=[^/{}])\{\}$", "", s)          # `/api/threads${qs}`: a trailing placeholder glued to a segment is a query string
    return s or "/"


class _TS:
    def __init__(self, fa: FileAnalysis, rel: str, src: bytes, lang: str):
        self._env_stack: list[list[str]] = []
        self.fa, self.rel, self.src, self.lang = fa, rel, src, lang
        self.mod = module_id_for(rel)
        self.scope: list[str] = []
        self.local_defs: dict[str, str] = {}
        self.describe: list[str] = []
        self.is_test_file = bool(TEST_FILE.search(rel))

    def sym_id(self, name: str) -> str:
        return f"symbol:{self.rel}:" + ".".join([*self.scope, name])

    def current(self) -> str:
        return f"symbol:{self.rel}:" + ".".join(self.scope) if self.scope else self.mod

    def edge(self, src: str, dst: str, et: EdgeType, conf: float = 1.0, **attrs) -> None:
        self.fa.edges.append(Edge(src=src, dst=dst, type=et, path=self.rel, confidence=conf, provenance=Provenance.STATIC, attrs=attrs))

    def node(self, n: Node) -> None:
        self.fa.nodes.append(n)

    # -- walk ------------------------------------------------------------------------------------
    def run(self, root) -> None:
        self._prescan(root)
        self._walk(root)

    def _prescan(self, root) -> None:
        for ch in root.children:
            target = ch
            if ch.type == "export_statement":
                target = _child(ch, "declaration") or ch
            name = self._decl_name(target)
            if name:
                self.local_defs[name] = self.sym_id(name)
                if ch.type == "export_statement" or ch.type.startswith("export"):
                    self.fa.exports[name] = self.sym_id(name)

    def _decl_name(self, n) -> str | None:
        if n.type in ("function_declaration", "class_declaration", "abstract_class_declaration", "interface_declaration",
                      "type_alias_declaration", "enum_declaration"):
            nm = _child(n, "name")
            return _text(nm, self.src) if nm else None
        if n.type in ("lexical_declaration", "variable_declaration"):
            for d in n.children:
                if d.type == "variable_declarator":
                    nm, val = _child(d, "name"), _child(d, "value")
                    if nm and val is not None and val.type in ("arrow_function", "function_expression", "function", "call_expression", "class"):
                        return _text(nm, self.src)
        return None

    def _walk(self, n) -> None:
        t = n.type
        if t == "import_statement":
            self._import(n); return
        if t == "export_statement":
            decl = _child(n, "declaration")
            if decl is not None:
                self._walk(decl)
            else:
                for ch in n.children:
                    self._walk(ch)
            return
        if t in ("function_declaration", "class_declaration", "abstract_class_declaration", "method_definition",
                 "interface_declaration", "type_alias_declaration", "enum_declaration"):
            self._definition(n); return
        if t in ("lexical_declaration", "variable_declaration"):
            handled = False
            for d in n.children:
                if d.type == "variable_declarator":
                    nm, val = _child(d, "name"), _child(d, "value")
                    if nm and val is not None and val.type in ("arrow_function", "function_expression", "function"):
                        self._function_like(_text(nm, self.src), d, val, kind="function"); handled = True
            if handled:
                return
        if t == "call_expression" and self._call(n):
            return
        if t in ("string", "template_string"):
            self._sql(n)
            return
        for ch in n.children:
            self._walk(ch)

    def _sql(self, n) -> None:
        """SQL in string literals -> table reads/writes from the enclosing function (same rules as the Python analyzer)."""
        text = _text(n, self.src)[1:-1]
        if not looks_like_sql(text):
            return
        reads, writes = tables_in(text)
        owner = self.current()
        for t, et in [*((t, EdgeType.READS) for t in reads), *((t, EdgeType.WRITES) for t in writes)]:
            self.node(Node(id=f"table:{t}", type=NodeType.TABLE, name=t))
            self.edge(owner, f"table:{t}", et, 0.8, tenant_filter=mentions_tenant(text))

    def _middleware(self, args) -> tuple[bool, bool, list[str]]:
        """Express-style middleware between the path and the handler: authentication, tenant scoping, required roles."""
        auth = tenant = False
        roles: list[str] = []
        for a in args:
            name = _text(a, self.src)
            head = name.split("(", 1)[0]
            if TENANT_MW.search(head):
                tenant = auth = True
            elif AUTH_MW.search(head):
                auth = True
            if a.type == "call_expression" and ROLE_MW.search(head):
                roles += re.findall(r"['\"]([A-Za-z_][\w-]*)['\"]", name)
                auth = True
        return auth, tenant, roles

    def _import(self, n) -> None:
        srcnode = _child(n, "source")
        if srcnode is None:
            return
        source = _text(srcnode, self.src).strip("'\"`")
        names: list[str] = []
        for ch in n.children:
            if ch.type == "import_clause":
                for c in ch.children:
                    if c.type == "identifier":
                        names.append(_text(c, self.src))
                    elif c.type == "named_imports":
                        for spec in c.children:
                            if spec.type == "import_specifier":
                                nm = _child(spec, "name"); al = _child(spec, "alias")
                                names.append(_text(al or nm, self.src))
                                self.fa.imports[_text(al or nm, self.src)] = f"{source}#{_text(nm, self.src)}"
                    elif c.type == "namespace_import":
                        for i in c.children:
                            if i.type == "identifier":
                                self.fa.imports[_text(i, self.src)] = f"{source}#*"
        for nm in names:
            self.fa.imports.setdefault(nm, f"{source}#default")
        self.fa.refs.append(Ref(src=self.mod, parts=[source], kind="import", line=n.start_point[0] + 1))

    def _definition(self, n) -> None:
        nm = _child(n, "name")
        name = _text(nm, self.src) if nm else "<anonymous>"
        if n.type in ("class_declaration", "abstract_class_declaration"):
            sid = self.sym_id(name)
            self.node(Node(id=sid, type=NodeType.SYMBOL, name=name, path=self.rel, span=(n.start_point[0] + 1, n.end_point[0] + 1),
                           lang=self.lang, tier=1, attrs={"kind": "class", "exported": name in self.fa.exports}))
            self.edge(self.current(), sid, EdgeType.CONTAINS)
            self.scope.append(name)
            body = _child(n, "body")
            for ch in (body.children if body else []):
                self._walk(ch)
            self.scope.pop()
            return
        if n.type in ("interface_declaration", "type_alias_declaration", "enum_declaration"):
            sid = self.sym_id(name)
            fields = [_text(_child(c, "name"), self.src) for c in self._iter(n) if c.type == "property_signature" and _child(c, "name")]
            self.node(Node(id=sid, type=NodeType.SYMBOL, name=name, path=self.rel, span=(n.start_point[0] + 1, n.end_point[0] + 1),
                           lang=self.lang, tier=1, attrs={"kind": "type", "fields": fields, "exported": name in self.fa.exports}))
            self.edge(self.current(), sid, EdgeType.CONTAINS)
            return
        self._function_like(name, n, n, kind="method" if n.type == "method_definition" else "function")

    def _iter(self, n):
        stack = [n]
        while stack:
            c = stack.pop()
            yield c
            stack.extend(c.children)

    def _function_like(self, name: str, decl, fn, kind: str) -> None:
        sid = self.sym_id(name)
        span = (decl.start_point[0] + 1, decl.end_point[0] + 1)
        returns_jsx = any(c.type in ("jsx_element", "jsx_self_closing_element", "jsx_fragment") for c in self._iter(fn))
        params = _child(fn, "parameters")
        attrs = {"kind": kind, "exported": name in self.fa.exports, "async": any(c.type == "async" for c in fn.children),
                 "params": [_text(p, self.src)[:40] for p in (params.children if params else []) if p.type not in ("(", ")", ",")]}
        if returns_jsx and name[:1].isupper():
            cid = f"component:{self.rel}:{name}"
            self.node(Node(id=cid, type=NodeType.COMPONENT, name=name, path=self.rel, span=span, lang=self.lang, tier=1, attrs=attrs))
            self.edge(self.current(), cid, EdgeType.CONTAINS)
            self.local_defs[name] = cid
            owner = cid
        else:
            self.node(Node(id=sid, type=NodeType.SYMBOL, name=name, path=self.rel, span=span, lang=self.lang, tier=1, attrs=attrs))
            self.edge(self.current(), sid, EdgeType.CONTAINS)
            owner = sid
        self.scope.append(name)
        body = _child(fn, "body")
        self._env_stack.append([a or b for a, b in ENV_READ.findall(_text(fn, self.src))])
        for ch in (body.children if body is not None else fn.children):
            self._walk(ch)
        self._env_stack.pop()
        self.scope.pop()
        del owner

    def _parts(self, fn) -> list[str] | None:
        """identifier / this / member chains -> parts; call receivers get a '()' suffix; anything else -> None."""
        if fn.type in ("identifier", "this", "super", "property_identifier"):
            return [_text(fn, self.src)]
        if fn.type == "member_expression":
            obj, prop = _child(fn, "object"), _child(fn, "property")
            base = self._parts(obj) if obj is not None else None
            return base + [_text(prop, self.src)] if base and prop is not None else None
        if fn.type == "call_expression":
            inner = _child(fn, "function")
            base = self._parts(inner) if inner is not None else None
            return base[:-1] + [base[-1] + "()"] if base else None
        if fn.type in ("non_null_expression", "parenthesized_expression", "await_expression") and fn.children:
            return self._parts(fn.children[1] if fn.type == "parenthesized_expression" else fn.children[0])
        return None

    def _call(self, n) -> bool:
        """Returns True when the call was consumed (tests), so the walker must not descend again."""
        fn = _child(n, "function")
        args = _child(n, "arguments")
        if fn is None:
            return False
        parts = self._parts(fn)
        if parts is None:
            if fn.type == "subscript_expression":
                self.fa.dynamic.append(f"{n.start_point[0] + 1}: dynamic callee {_text(fn, self.src)[:40]!r}")
            return False
        arglist = [a for a in (args.children if args else []) if a.type not in ("(", ")", ",")]
        line = n.start_point[0] + 1
        owner = self.current()
        # feature flags: isEnabled("bulk_edit", tenant)
        if parts[-1] in FLAG_FUNCS and arglist and arglist[0].type == "string":
            flag = _text(arglist[0], self.src).strip("'\"`")
            self.node(Node(id=f"flag:{flag}", type=NodeType.FLAG, name=flag))
            self.edge(owner, f"flag:{flag}", EdgeType.GUARDED_BY, 0.9)
        # outbound calls to another system from a function that reads its address from the environment
        if (parts[0].rstrip("()") in OUTBOUND or parts[-1] == "fetch") and self._env_stack and self._env_stack[-1] and owner.startswith("symbol:"):
            envs = self._env_stack[-1]
            env = next((v for v in envs if ENV_URL.search(v)), envs[0])
            dname = re.sub(r"[^a-z0-9]+", "_", ENV_URL.sub("", env).lower()).strip("_") or "service"
            dep = f"dependency:{dname}"
            self.node(Node(id=dep, type=NodeType.DEPENDENCY, name=dname, attrs={"kind": "llm" if LLM_ENV.search(env) else "http", "client": parts[0].rstrip("()"),
                                                                              "env": env, "line": line}))
            self.edge(owner, dep, EdgeType.CALLS, 0.8, external=True)
        # tests
        if parts and parts[-1] in ("describe", "it", "test") and arglist and arglist[0].type in ("string", "template_string"):
            title = _text(arglist[0], self.src).strip("'\"`")
            if parts[-1] == "describe":
                self.describe.append(title)
                for a in arglist[1:]:
                    self._walk(a)
                self.describe.pop()
                return True
            tid = f"test:{self.rel}::" + " > ".join([*self.describe, title])
            self.node(Node(id=tid, type=NodeType.TEST, name=title, path=self.rel, span=(line, n.end_point[0] + 1), lang=self.lang, tier=1,
                           attrs={"framework": "playwright" if "page" in _text(n, self.src)[:200] else "vitest/jest", "suite": " > ".join(self.describe)}))
            self.edge(self.current(), tid, EdgeType.CONTAINS)
            self.scope.append("__test__")
            saved = self.sym_id
            self.sym_id = lambda name, _t=tid: _t
            self._test_owner = tid
            for a in arglist[1:]:
                self._walk_test(a, tid)
            self.sym_id = saved
            self.scope.pop()
            return True
        # HTTP consumers: fetch(url, {method}), axios.get(url), http.post(url), this.http.get(url), and project wrappers such as
        # apiFetch("/api/x", {method: "POST"}) / authRequest(...) when called with a literal URL path
        wrapper = bool(parts) and parts[-1] != "fetch" and WRAPPER_FN.match(parts[-1]) is not None
        if parts and (parts[-1] == "fetch" or wrapper or (len(parts) >= 2 and parts[-1] in HTTP_METHODS and parts[-2] in
                                                ("axios", "http", "client", "api", "request", "ky", "got", "$http", "httpClient"))) and arglist:
            url = _text(arglist[0], self.src)
            if wrapper and not _path_pattern(url).lstrip("{}").startswith("/"):
                url = ""
            if url and url[0] in "'\"`":
                method = parts[-1].upper() if parts[-1] != "fetch" and not wrapper else "GET"
                if (parts[-1] == "fetch" or wrapper) and len(arglist) > 1:
                    m = re.search(r"method:\s*['\"](\w+)['\"]", _text(arglist[1], self.src))
                    if m:
                        method = m.group(1).upper()
                self.fa.http_refs.append(HttpRef(src=owner, method=method, path_pattern=_path_pattern(url), line=line))
        # express/koa/fastify/hono routes: app.get('/x', handler)
        if len(parts) >= 2 and parts[-1] in HTTP_METHODS | {"all", "route"} and parts[-2] in ("app", "router", "server", "fastify", "api") \
                and arglist and arglist[0].type in ("string", "template_string"):
            path = _path_pattern(_text(arglist[0], self.src))
            method = parts[-1].upper() if parts[-1] != "all" else "GET"
            eid = f"endpoint:{method} {path}"
            handler = owner
            if len(arglist) > 1 and arglist[-1].type == "identifier":
                handler = self.local_defs.get(_text(arglist[-1], self.src), owner)
            auth, tenant, roles = self._middleware(arglist[1:-1])
            params = re.findall(r":([A-Za-z_]\w*)", _text(arglist[0], self.src))
            self.node(Node(id=eid, type=NodeType.ENDPOINT, name=f"{method} {path}", path=self.rel, lang=self.lang, tier=1, span=(line, n.end_point[0] + 1),
                           attrs={"method": method, "path": path, "handler": handler, "pattern": path, "framework": "node", "authenticated": auth,
                                  "tenant_scoped": tenant, "roles": roles, "path_params": params}))
            self.edge(eid, handler, EdgeType.ROUTES_TO)
            if tenant:
                self.edge(eid, TENANT_BOUNDARY, EdgeType.SCOPED_BY, 0.8)
                if handler != owner:
                    self.edge(handler, TENANT_BOUNDARY, EdgeType.SCOPED_BY, 0.8)
            if auth:
                self.edge(eid, AUTH_BOUNDARY, EdgeType.SCOPED_BY, 0.8)
        kind = "call" if len(parts) == 1 else ("self" if parts[0] == "this" else "local_method")
        if parts[0] in self.fa.imports or parts[0] in self.local_defs:
            kind = "call"
        self.fa.refs.append(Ref(src=owner, parts=parts, kind=kind, line=line))
        for a in arglist:  # callbacks passed by name: items.map(formatTotal)
            if a.type == "identifier" and (t := _text(a, self.src)) and (t in self.local_defs or t in self.fa.imports):
                self.fa.refs.append(Ref(src=owner, parts=[t], kind="name", line=line))
        return False

    def _walk_test(self, n, tid: str) -> None:
        if n.type == "call_expression":
            fn = _child(n, "function")
            parts = self._parts(fn) if fn is not None else None
            if parts:
                if parts[0] in self.fa.imports or parts[0] in self.local_defs:
                    self.fa.refs.append(Ref(src=tid, parts=parts, kind="call", line=n.start_point[0] + 1))
                if parts and parts[-1] in ("goto", "visit") and (args := _child(n, "arguments")) is not None and len(args.children) > 2:
                    url = _text(args.children[1], self.src)
                    if url[:1] in "'\"`":
                        self.fa.http_refs.append(HttpRef(src=tid, method="GET", path_pattern=_path_pattern(url), line=n.start_point[0] + 1))
                if parts and parts[-1] in HTTP_METHODS and len(parts) >= 2 and parts[-2].rstrip("()") in TEST_HTTP_RECEIVERS \
                        and (args := _child(n, "arguments")) is not None and len(args.children) > 2:
                    url = _text(args.children[1], self.src)
                    if url[:1] in "'\"`":
                        self.fa.http_refs.append(HttpRef(src=tid, method=parts[-1].upper(), path_pattern=_path_pattern(url), line=n.start_point[0] + 1))
        for ch in n.children:
            self._walk_test(ch, tid)


def analyze(root: Path, rel: str, source: bytes, lang: str) -> FileAnalysis:
    fa = FileAnalysis(path=rel, lang=lang, tier=1, lines=source.count(b"\n") + 1, module_id=module_id_for(rel))
    fa.is_test_file = bool(TEST_FILE.search(rel))
    fa.nodes.append(Node(id=f"file:{rel}", type=NodeType.FILE, name=rel, path=rel, lang=lang, tier=1,
                         attrs={"lines": fa.lines, "test_file": fa.is_test_file}))
    fa.nodes.append(Node(id=fa.module_id, type=NodeType.MODULE, name=fa.module_id.split(":", 1)[1], path=rel, lang=lang, tier=1,
                         attrs={"test_module": fa.is_test_file}))
    fa.edges.append(Edge(src=f"file:{rel}", dst=fa.module_id, type=EdgeType.CONTAINS, path=rel))
    grammar = {"typescript": "typescript", "tsx": "tsx", "javascript": "javascript"}[lang]
    if rel.endswith(".jsx"):
        grammar = "tsx"
    try:
        tree = _parser(grammar).parse(source)
    except Exception as e:  # noqa: BLE001  grammar missing or parser failure -> degrade to Tier 3
        fa.tier = 3
        fa.parse_errors.append(f"{rel}: tree-sitter unavailable ({type(e).__name__}: {e})")
        return fa
    if tree.root_node.has_error:
        fa.parse_errors.append(f"{rel}: syntax errors (partial analysis)")
    _TS(fa, rel, source, lang).run(tree.root_node)
    _apply_path_aliases(root, rel, fa)
    return fa


def _load_jsonc(path: Path) -> dict:
    """tsconfig/jsconfig allow comments and trailing commas."""
    import json

    text = path.read_text(errors="replace")
    text = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', lambda m: m.group(1) or "", text, flags=re.DOTALL)
    text = re.sub(r",(\s*[}\]])", r"\1", text)
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


@functools.lru_cache(maxsize=256)
def _aliases_for_dir(root: str, rel_dir: str) -> tuple[str, tuple[tuple[str, str], ...]] | None:
    """Nearest tsconfig/jsconfig `compilerOptions.paths` above rel_dir: (base dir relative to root, ((pattern, target), ...))."""
    d = Path(rel_dir)
    while True:
        for name in ("tsconfig.json", "jsconfig.json"):
            cfg = Path(root) / d / name
            if cfg.is_file():
                data, seen = _load_jsonc(cfg), 0
                opts = data.get("compilerOptions", {}) if isinstance(data.get("compilerOptions"), dict) else {}
                cfg_dir = d
                while "paths" not in opts and isinstance(data.get("extends"), str) and data["extends"].startswith(".") and seen < 3:
                    ext = (cfg.parent / data["extends"]).resolve()
                    ext = ext if ext.suffix == ".json" else ext.with_suffix(".json")
                    if not ext.is_file() or Path(root).resolve() not in ext.parents:
                        break
                    cfg, data, seen = ext, _load_jsonc(ext), seen + 1
                    opts = data.get("compilerOptions", {}) if isinstance(data.get("compilerOptions"), dict) else {}
                    cfg_dir = ext.parent.relative_to(Path(root).resolve())
                paths = opts.get("paths")
                if not isinstance(paths, dict) or not paths:
                    return None
                base = posixpath.normpath(posixpath.join(cfg_dir.as_posix(), str(opts.get("baseUrl", "."))))
                return base, tuple((k, v[0]) for k, v in paths.items() if isinstance(v, list) and v and isinstance(v[0], str))
        if d == Path(".") or d == Path(""):
            return None
        d = d.parent


def _resolve_alias(source: str, rel: str, aliases: tuple[str, tuple[tuple[str, str], ...]]) -> str | None:
    base, pairs = aliases
    for pattern, target in pairs:
        if "*" in pattern:
            pre, post = pattern.split("*", 1)
            if source.startswith(pre) and source.endswith(post) and len(source) >= len(pre) + len(post):
                star = source[len(pre): len(source) - len(post)]
                hit = target.replace("*", star)
                break
        elif source == pattern:
            hit = target
            break
    else:
        return None
    dest = posixpath.normpath(posixpath.join(base, hit))
    out = posixpath.relpath(dest, posixpath.dirname(rel) or ".")
    return out if out.startswith(".") else "./" + out


def _apply_path_aliases(root: Path, rel: str, fa: FileAnalysis) -> None:
    """Rewrite `@/lib/api` style imports (tsconfig `paths`) to relative imports so they resolve to repo modules."""
    aliases = _aliases_for_dir(str(root), posixpath.dirname(rel) or ".")
    if not aliases:
        return
    for k, v in list(fa.imports.items()):
        src, sep, name = v.partition("#")
        if not src.startswith(".") and (new := _resolve_alias(src, rel, aliases)):
            fa.imports[k] = f"{new}{sep}{name}"
    for ref in fa.refs:
        if ref.kind == "import" and ref.parts and not ref.parts[0].startswith(".") and (new := _resolve_alias(ref.parts[0], rel, aliases)):
            ref.parts = [new, *ref.parts[1:]]
