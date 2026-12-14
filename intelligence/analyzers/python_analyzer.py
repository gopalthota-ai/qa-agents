"""Tier 1 Python analyzer built on the standard `ast` module.

Emits modules, symbols, endpoints (FastAPI/Flask/Starlette decorators), tables (SQL strings and ORM
`__tablename__`), flags, tests, tenant scoping, sensitive fields, and unresolved references for the resolver.
"""
from __future__ import annotations

import ast
import builtins
import re
import sys
from pathlib import Path

from intelligence.graph.model import Edge, EdgeType, Node, NodeType
from qa_core.schemas.common import Provenance

from .base import FileAnalysis, HttpRef, Ref
from .sql_analyzer import is_migration_path
from .sqltext import SENSITIVE, looks_like_sql, mentions_tenant, tables_in

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}
FLAG_FUNCS = {"is_enabled", "flag_enabled", "feature_enabled", "is_feature_enabled", "get_flag", "is_active", "enabled"}
CLIENT_NAMES = {"client", "c", "api", "http", "test_client", "app_client", "async_client", "ac"}
OUTBOUND_CLIENTS = {"httpx", "requests", "aiohttp", "urllib", "urllib3", "urlopen", "boto3", "redis", "pika", "kafka", "stripe", "openai", "anthropic", "grpc", "pymongo", "psycopg", "psycopg2", "asyncpg"}
OUTBOUND_CALLS = HTTP_METHODS | {"request", "urlopen", "Client", "AsyncClient", "Session", "ClientSession", "client", "resource", "Redis", "from_url", "BlockingConnection", "KafkaProducer", "KafkaConsumer", "insecure_channel", "secure_channel", "connect", "MongoClient", "create_pool"}
LLM_ENV_RE = re.compile(r"(LLM|OPENAI|ANTHROPIC|OLLAMA|GEMINI|MISTRAL|COHERE|BEDROCK|VERTEX|AZURE_AI|INFERENCE|CHAT_?MODEL|EMBEDDING)", re.IGNORECASE)
ENV_URL_RE = re.compile(r"_(SERVICE_)?(URL|URI|HOST|HOSTNAME|ENDPOINT|BASE_URL|ADDR|ADDRESS|DSN)$")
ENV_READERS = {("os", "environ", "get"), ("os", "getenv"), ("environ", "get"), ("getenv",), ("os", "environ", "__getitem__")}
TENANT_WORDS = ("tenant_id", "tenant", "org_id", "organization_id", "account_id", "workspace_id")
BUILTINS = set(dir(builtins))
STDLIB = set(sys.stdlib_module_names)
TENANT_BOUNDARY = "boundary:tenant"
AUTH_BOUNDARY = "boundary:auth"


def module_name(rel: str) -> str:
    p = Path(rel)
    parts = list(p.with_suffix("").parts)
    if parts and parts[0] in ("src", "lib") and len(parts) > 1:
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _is_test_path(rel: str) -> bool:
    name = Path(rel).name
    return name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py" or "/tests/" in f"/{rel}"


def _dotted(node: ast.AST) -> list[str] | None:
    """Name / Attribute chain -> parts; Call receivers are marked with '()' suffix."""
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return base + [node.attr] if base else None
    if isinstance(node, ast.Call):
        base = _dotted(node.func)
        return base[:-1] + [base[-1] + "()"] if base else None
    return None


def _const_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _path_pattern(node: ast.AST) -> str | None:
    """'/orders/{id}' or f'/orders/{oid}' -> '/orders/{}' (query string stripped)."""
    if (s := _const_str(node)) is not None:
        return re.sub(r"\{[^}]*\}", "{}", s.split("?")[0])
    if isinstance(node, ast.JoinedStr):
        out = ""
        for v in node.values:
            if isinstance(v, ast.Constant):
                out += str(v.value)
            else:
                out += "{}"
        return out.split("?")[0]
    return None


APP_FACTORIES = {"FastAPI", "Flask", "APIRouter", "Blueprint", "Router", "getLogger", "Logger", "TypeVar", "Celery", "Typer", "Console"}


def _type_names(annotation: ast.AST) -> list[list[str]]:
    """Dotted class names inside an annotation (`list[OrderCreate | None]` -> [['OrderCreate']])."""
    out: list[list[str]] = []
    for n in ast.walk(annotation):
        if isinstance(n, ast.Name | ast.Attribute) and (p := _dotted(n)) and p[0] not in BUILTINS and p[-1][:1].isupper():
            out.append(p)
    # ast.walk yields nested attribute parts too; keep the longest unique chains
    uniq: list[list[str]] = []
    for p in sorted(out, key=len, reverse=True):
        if not any(q[: len(p)] == p for q in uniq):
            uniq.append(p)
    return uniq


class _Visitor(ast.NodeVisitor):
    def __init__(self, fa: FileAnalysis, mod: str, rel: str):
        self.fa, self.mod, self.rel = fa, mod, rel
        self.scope: list[str] = []            # qualname parts
        self.class_stack: list[str] = []
        self.router_prefix: dict[str, str] = {}
        self.local_defs: dict[str, str] = {}  # top-level name -> node id
        self.fixtures: set[str] = set()
        self._local_origins: dict[str, list[str]] = {}
        self.module_origins: dict[str, list[str]] = {}
        self.module_vars: dict[str, str] = {}
        self.module_id = f"module:{mod}"
        self.is_test_file = _is_test_path(rel)

    # -- helpers ---------------------------------------------------------------------------------
    def _sym_id(self, name: str) -> str:
        return f"symbol:{self.mod}." + ".".join([*self.scope, name])

    def _current(self) -> str:
        return f"symbol:{self.mod}." + ".".join(self.scope) if self.scope else self.module_id

    def _add_node(self, node: Node) -> None:
        self.fa.nodes.append(node)

    def _add_edge(self, src: str, dst: str, et: EdgeType, conf: float = 1.0, prov: Provenance = Provenance.STATIC,
                  **attrs) -> None:
        self.fa.edges.append(Edge(src=src, dst=dst, type=et, path=self.rel, confidence=conf, provenance=prov, attrs=attrs))

    # -- module level ----------------------------------------------------------------------------
    def visit_Module(self, node: ast.Module) -> None:
        for stmt in node.body:
            if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call):
                fn = _dotted(stmt.value.func) or []
                if fn and fn[-1] in ("APIRouter", "Blueprint", "Router"):
                    prefix = ""
                    for kw in stmt.value.keywords:
                        if kw.arg in ("prefix", "url_prefix") and (s := _const_str(kw.value)) is not None:
                            prefix = s
                    for t in stmt.targets:
                        if isinstance(t, ast.Name):
                            self.router_prefix[t.id] = prefix
        for stmt in node.body:
            if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                self.local_defs[stmt.name] = self._sym_id(stmt.name)
                continue
            targets = [t for t in getattr(stmt, "targets", [getattr(stmt, "target", None)]) if isinstance(t, ast.Name)] \
                if isinstance(stmt, ast.Assign | ast.AnnAssign) else []
            value = getattr(stmt, "value", None)
            if isinstance(stmt, ast.Assign) and isinstance(value, ast.Call) and len(targets) == 1 and (parts := _dotted(value.func)):
                self.module_origins[targets[0].id] = parts[:-1] + [parts[-1] + "()"]
            # module-level variables are symbols too: a changed constant/cache/config object impacts every reader
            for t in targets:
                if t.id in self.router_prefix or t.id.startswith("__") or (isinstance(value, ast.Call) and (p := _dotted(value.func)) and p[-1] in APP_FACTORIES):
                    continue
                vid = self._sym_id(t.id)
                self.module_vars[t.id] = vid
                self._add_node(Node(id=vid, type=NodeType.SYMBOL, name=t.id, path=self.rel, span=(stmt.lineno, stmt.end_lineno or stmt.lineno), lang="python", tier=1,
                                    attrs={"kind": "variable", "module": self.mod, "value_type": type(value).__name__ if value is not None else None,
                                           "mentions": sorted({n.id for n in ast.walk(stmt) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(stmt) if isinstance(n, ast.Attribute)})[:30]}))
                self._add_edge(self.module_id, vid, EdgeType.CONTAINS)
            if isinstance(value, ast.Dict) and ("flag" in self.mod.lower() or any("flag" in t.id.lower() for t in targets)):
                for k in value.keys:
                    if (name := _const_str(k)) and re.match(r"^[a-z][a-z0-9_.-]*$", name):
                        self._add_node(Node(id=f"flag:{name}", type=NodeType.FLAG, name=name, attrs={"defined_in": self.mod}))
                        self._add_edge(self.module_id, f"flag:{name}", EdgeType.DEFINES, 0.8)
                        for t in targets:
                            self._add_edge(self.module_vars[t.id], f"flag:{name}", EdgeType.DEFINES, 0.9)
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            self.fa.imports[a.asname or a.name.split(".")[0]] = a.name
            self.fa.refs.append(Ref(src=self.module_id, parts=a.name.split("."), kind="import", line=node.lineno))

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        base = node.module or ""
        if node.level:
            pkg = self.mod.split(".")
            if not self.rel.endswith("__init__.py"):
                pkg = pkg[:-1]
            pkg = pkg[: len(pkg) - (node.level - 1)] if node.level > 1 else pkg
            base = ".".join([*pkg, base]) if base else ".".join(pkg)
        for a in node.names:
            target = f"{base}.{a.name}" if a.name != "*" else base
            self.fa.imports[a.asname or a.name] = target
            self.fa.refs.append(Ref(src=self.module_id, parts=target.split("."), kind="import", line=node.lineno))

    # -- definitions -----------------------------------------------------------------------------
    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        sid = self._sym_id(node.name)
        bases = [".".join(_dotted(b) or ["?"]) for b in node.bases]
        fields: list[str] = []
        field_types: dict[str, str] = {}
        field_required: dict[str, bool] = {}
        sensitive: list[str] = []
        tablename: str | None = None
        for stmt in node.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                fields.append(stmt.target.id)
                field_types[stmt.target.id] = ast.unparse(stmt.annotation)
                field_required[stmt.target.id] = stmt.value is None or (isinstance(stmt.value, ast.Call) and not any(
                    kw.arg in ("default", "default_factory") for kw in stmt.value.keywords) and not stmt.value.args)
                if SENSITIVE.search(stmt.target.id):
                    sensitive.append(stmt.target.id)
            if isinstance(stmt, ast.Assign):
                for t in stmt.targets:
                    if isinstance(t, ast.Name) and t.id == "__tablename__":
                        tablename = _const_str(stmt.value)
        attrs = {"kind": "class", "bases": bases, "fields": fields, "field_types": field_types, "field_required": field_required, "sensitive_fields": sensitive,
                 "doc": (ast.get_docstring(node) or "")[:300], "module": self.mod, "decorators": self._decorator_names(node)}
        self._add_node(Node(id=sid, type=NodeType.SYMBOL, name=node.name, path=self.rel, span=(node.lineno, node.end_lineno or node.lineno),
                            lang="python", tier=1, attrs=attrs))
        self._add_edge(self._current(), sid, EdgeType.CONTAINS)
        if tablename:
            self._add_node(Node(id=f"table:{tablename}", type=NodeType.TABLE, name=tablename,
                                attrs={"orm": True, "sensitive_columns": sensitive, "has_tenant_id": any(f in fields for f in TENANT_WORDS)}))
            self._add_edge(sid, f"table:{tablename}", EdgeType.DEFINES, 0.95)
        self.scope.append(node.name); self.class_stack.append(node.name)
        self.generic_visit(node)
        self.scope.pop(); self.class_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._function(node)

    def _decorator_names(self, node: ast.AST) -> list[str]:
        out = []
        for d in getattr(node, "decorator_list", []):
            parts = _dotted(d)
            out.append(".".join(parts) if parts else ast.unparse(d)[:60])
        return out

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        sid = self._sym_id(node.name)
        params = [a.arg for a in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]]
        annotations = {a.arg: ast.unparse(a.annotation) for a in [*node.args.args, *node.args.kwonlyargs] if a.annotation}
        decorators = self._decorator_names(node)
        is_fixture = any(d.endswith("fixture") for d in decorators)
        is_test = self.is_test_file and node.name.startswith("test") and not is_fixture
        body_src = ast.unparse(node)
        tenant_scoped = any(w in params for w in TENANT_WORDS) or any(f".{w}" in body_src for w in TENANT_WORDS) \
            or any(mentions_tenant(s) for s in self._strings(node))
        dep_names: list[str] = []
        roles: list[str] = []
        body_params: dict[str, str] = {}
        for a in [*node.args.args, *node.args.kwonlyargs]:
            if a.annotation is not None and (t := _dotted(a.annotation)) and t[-1][:1].isupper() and t[-1] not in ("Depends", "Header", "Query", "Request", "Response"):
                body_params[a.arg] = ".".join(t)
        header_params: list[str] = []
        for a, dflt in zip(node.args.args[len(node.args.args) - len(node.args.defaults):], node.args.defaults, strict=False):
            if isinstance(dflt, ast.Call) and (h := _dotted(dflt.func)) and h[-1] == "Header":
                header_params.append(a.arg)
                body_params.pop(a.arg, None)
            if isinstance(dflt, ast.Call) and (p := _dotted(dflt.func)) and p[-1] == "Depends" and dflt.args:
                inner = _dotted(dflt.args[0])
                if inner:
                    dep_names.append(".".join(inner))
                    self.fa.refs.append(Ref(src=sid, parts=[x.rstrip("()") for x in inner], kind="call", line=node.lineno))
                if isinstance(dflt.args[0], ast.Call) and (q := _dotted(dflt.args[0].func)) and q[-1] == "require_role":
                    roles = [s for s in (_const_str(x) for x in dflt.args[0].args) if s]
                body_params.pop(a.arg, None)
        mentions = sorted({n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
                          | {w for s in self._strings(node) for w in re.findall(r"[a-z_]{4,}", s.lower())})[:60]
        attrs = {"kind": "method" if self.class_stack else "function", "params": params, "annotations": annotations, "mentions": mentions,
                 "returns": ast.unparse(node.returns) if node.returns else None, "decorators": decorators,
                 "doc": (ast.get_docstring(node) or "")[:300], "module": self.mod, "tenant_scoped": tenant_scoped,
                 "depends": dep_names, "header_params": header_params, "async": isinstance(node, ast.AsyncFunctionDef), "is_fixture": is_fixture,
                 "complexity": sum(isinstance(n, ast.If | ast.For | ast.While | ast.Try | ast.With | ast.BoolOp) for n in ast.walk(node)) + 1}
        if is_test:
            tid = f"test:{self.rel}::" + "::".join([*self.class_stack, node.name])
            self._add_node(Node(id=tid, type=NodeType.TEST, name=node.name, path=self.rel, span=(node.lineno, node.end_lineno or node.lineno),
                                lang="python", tier=1, attrs={"framework": "pytest", "module": self.mod, "fixtures": params}))
            self._add_edge(self._current(), tid, EdgeType.CONTAINS)
            for p in params:
                self.fa.refs.append(Ref(src=tid, parts=[p], kind="fixture", line=node.lineno))
            seen_names: set[str] = set()
            for n in ast.walk(node):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id not in seen_names \
                        and (n.id in self.fa.imports or n.id in self.local_defs):
                    seen_names.add(n.id)
                    self.fa.refs.append(Ref(src=tid, parts=[n.id], kind="name", line=n.lineno))
            owner = tid
        else:
            self._add_node(Node(id=sid, type=NodeType.SYMBOL, name=node.name, path=self.rel, span=(node.lineno, node.end_lineno or node.lineno),
                                lang="python", tier=1, attrs=attrs))
            self._add_edge(self._current(), sid, EdgeType.CONTAINS)
            if is_fixture:
                self.fixtures.add(node.name)
            owner = sid
            if tenant_scoped:
                self._add_edge(sid, TENANT_BOUNDARY, EdgeType.SCOPED_BY, 0.8)
            self._route_extra = (roles, body_params)
            self._routes(node, sid, dep_names, tenant_scoped)
        self._body(node, owner)

    def _routes(self, node: ast.AST, sid: str, dep_names: list[str], tenant_scoped: bool) -> None:
        for d in getattr(node, "decorator_list", []):
            if not isinstance(d, ast.Call):
                continue
            parts = _dotted(d.func) or []
            if len(parts) < 2:
                continue
            obj, verb = parts[-2], parts[-1]
            methods: list[str] = []
            path = _const_str(d.args[0]) if d.args else None
            if verb in HTTP_METHODS:
                methods = [verb.upper()]
            elif verb in ("route", "api_route", "add_api_route"):
                methods = ["GET"]
                for kw in d.keywords:
                    if kw.arg == "methods" and isinstance(kw.value, ast.List | ast.Tuple):
                        methods = [str(_const_str(e)).upper() for e in kw.value.elts if _const_str(e)]
            if not methods or path is None:
                continue
            full = (self.router_prefix.get(obj, "") + path).rstrip("/") or "/"
            auth = any(n.split(".")[-1] in ("get_tenant", "current_session", "current_user", "get_current_user", "require_role",
                                            "require_role()", "login_required", "authenticated") for n in dep_names) \
                or any(x in ".".join(dep_names) for x in ("auth", "session", "user", "role", "tenant"))
            response_model = next((ast.unparse(kw.value) for kw in d.keywords if kw.arg == "response_model"), None)
            roles, body_params = getattr(self, "_route_extra", ([], {}))
            for m in methods:
                eid = f"endpoint:{m} {full}"
                self._add_node(Node(id=eid, type=NodeType.ENDPOINT, name=f"{m} {full}", path=self.rel, lang="python", tier=1,
                                    attrs={"method": m, "path": full, "handler": sid, "authenticated": auth, "response_model": response_model,
                                           "tenant_scoped": tenant_scoped, "pattern": re.sub(r"\{[^}]*\}", "{}", full), "roles": roles,
                                           "body_params": body_params, "path_params": re.findall(r"\{([^}:]+)", full),
                                           "router": f"{self.mod}.{obj}", "own_prefix": self.router_prefix.get(obj, ""), "route_path": path}))
                self._add_edge(eid, sid, EdgeType.ROUTES_TO)
                if tenant_scoped:
                    self._add_edge(eid, TENANT_BOUNDARY, EdgeType.SCOPED_BY, 0.8)
                if auth:
                    self._add_edge(eid, AUTH_BOUNDARY, EdgeType.SCOPED_BY, 0.8)

    def _strings(self, node: ast.AST) -> list[str]:
        out = []
        docstrings = {id(b.value) for b in ast.walk(node) if isinstance(b, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
                      and b.body and isinstance(b.body[0], ast.Expr) and isinstance(b.body[0].value, ast.Constant) for b in [b.body[0]]}
        for n in ast.walk(node):
            if id(n) in docstrings:
                continue
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) > 8:
                out.append(n.value)
            elif isinstance(n, ast.JoinedStr):
                out.append("".join(str(v.value) if isinstance(v, ast.Constant) else " ? " for v in n.values))
        return out

    def _origins(self, node: ast.AST) -> dict[str, list[str]]:
        """Local name -> origin parts: `db = get_db()` -> ['get_db()']; `ctx: T` -> ['T'] (type origin)."""
        origins: dict[str, list[str]] = {}
        args = getattr(node, "args", None)
        if args is not None:
            for a in [*args.args, *args.kwonlyargs, *args.posonlyargs]:
                if a.annotation is not None and (t := _dotted(a.annotation)):
                    origins[a.arg] = ["type:" + ".".join(t)]
        for n in ast.walk(node):
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                    and (parts := _dotted(n.value.func)):
                origins[n.targets[0].id] = parts[:-1] + [parts[-1] + "()"]
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.annotation is not None and (t := _dotted(n.annotation)):
                origins[n.target.id] = ["type:" + ".".join(t)]
        return origins

    def _body(self, node: ast.AST, owner: str) -> None:
        self._local_origins = self._origins(node)
        self._local_env = _env_reads(node)
        # SQL strings -> table reads/writes
        for s in self._strings(node):
            if looks_like_sql(s):
                reads, writes = tables_in(s)
                for t in reads:
                    self._add_node(Node(id=f"table:{t}", type=NodeType.TABLE, name=t))
                    self._add_edge(owner, f"table:{t}", EdgeType.READS, 0.8, tenant_filter=mentions_tenant(s))
                for t in writes:
                    self._add_node(Node(id=f"table:{t}", type=NodeType.TABLE, name=t))
                    self._add_edge(owner, f"table:{t}", EdgeType.WRITES, 0.8, tenant_filter=mentions_tenant(s))
        # calls, module-variable reads, parameter types
        local_names = {a.arg for a in getattr(getattr(node, "args", None), "args", [])} | {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        seen_vars: set[str] = set()
        for n in ast.walk(node):
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) and n is not node:
                continue  # nested defs are visited separately through generic_visit
            if isinstance(n, ast.Call):
                self._call(n, owner)
            elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in self.module_vars and n.id not in local_names and n.id not in seen_vars:
                seen_vars.add(n.id)
                self._add_edge(owner, self.module_vars[n.id], EdgeType.CALLS, 0.9, variable_ref=True)
        args = getattr(node, "args", None)
        if args is not None:
            for a in [*args.args, *args.kwonlyargs, *args.posonlyargs]:
                if a.annotation is not None:
                    for t in _type_names(a.annotation):
                        if t[0] in self.local_defs or t[0] in self.fa.imports:
                            self.fa.refs.append(Ref(src=owner, parts=t, kind="type", line=getattr(a, "lineno", 0)))
        # nested definitions
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                self.scope.append(getattr(node, "name", ""))
                self.visit(child)
                self.scope.pop()

    def _call(self, call: ast.Call, owner: str) -> None:
        parts = _dotted(call.func)
        if not parts:
            if isinstance(call.func, ast.Subscript):
                self.fa.dynamic.append(f"{call.lineno}: call through subscript (string-based dispatch)")
            return
        head, tail = parts[0], parts[-1]
        # dynamic indicators
        if tail in ("getattr", "__import__", "eval", "exec", "import_module", "globals", "locals", "vars") and (
                tail != "getattr" or (len(call.args) > 1 and _const_str(call.args[1]) is None)):
            self.fa.dynamic.append(f"{call.lineno}: {'.'.join(parts)}")
        # feature flags
        if tail in FLAG_FUNCS and call.args and (flag := _const_str(call.args[0])):
            self._add_node(Node(id=f"flag:{flag}", type=NodeType.FLAG, name=flag))
            self._add_edge(owner, f"flag:{flag}", EdgeType.GUARDED_BY, 0.9)
        # outbound calls to another system: httpx.get(url), requests.post(...), redis.Redis(...), boto3.client(...)
        if head in OUTBOUND_CLIENTS and (tail in OUTBOUND_CALLS or tail.lower() in HTTP_METHODS) and head not in self.local_defs:
            env = next((v for v in getattr(self, "_local_env", []) if ENV_URL_RE.search(v)), None) or next(iter(getattr(self, "_local_env", [])), None)
            name = re.sub(r"[^a-z0-9]+", "_", (ENV_URL_RE.sub("", env).lower() if env else Path(self.rel).stem.lower())).strip("_") or head
            kind = "llm" if head in ("openai", "anthropic") or (env and LLM_ENV_RE.search(env)) else "http" if head in ("httpx", "requests", "aiohttp", "urllib", "urllib3", "urlopen", "stripe", "openai", "anthropic") else (
                "cache" if head == "redis" else "queue" if head in ("pika", "kafka") else "db" if head in ("pymongo", "psycopg", "psycopg2", "asyncpg") else "service")
            dep = f"dependency:{name}"
            self._add_node(Node(id=dep, type=NodeType.DEPENDENCY, name=name, attrs={"kind": kind, "client": head, "env": env, "line": call.lineno}))
            self._add_edge(owner, dep, EdgeType.CALLS, 0.8, external=True)
            return
        # HTTP calls from tests/clients: client.post("/path")
        if len(parts) >= 2 and tail in HTTP_METHODS and head in CLIENT_NAMES and call.args:
            pat = _path_pattern(call.args[0])
            if pat:
                self.fa.http_refs.append(HttpRef(src=owner, method=tail.upper(), path_pattern=pat, line=call.lineno))
            return
        if len(parts) >= 2 and tail == "request" and head in CLIENT_NAMES and len(call.args) >= 2:
            m, pat = _const_str(call.args[0]), _path_pattern(call.args[1])
            if m and pat:
                self.fa.http_refs.append(HttpRef(src=owner, method=m.upper(), path_pattern=pat, line=call.lineno))
            return
        if head in BUILTINS and len(parts) == 1:
            return
        if head == "self" and self.class_stack:
            self.fa.refs.append(Ref(src=owner, parts=[*self.class_stack, *[p.rstrip("()") for p in parts[1:]]], kind="self", line=call.lineno))
            return
        origin = self._local_origins.get(head) or self.module_origins.get(head)
        if origin and len(parts) > 1 and head not in self.fa.imports and head not in self.local_defs:
            # method call on a local whose type we can trace: db = get_db(); db.one()  ->  ['get_db()', 'one']
            self.fa.refs.append(Ref(src=owner, parts=[*origin, *parts[1:]], kind="method", line=call.lineno))
            return
        if len(parts) > 1 and head not in self.fa.imports and head not in self.local_defs and head not in ("cls",):
            self.fa.refs.append(Ref(src=owner, parts=parts, kind="local_method", line=call.lineno))
            return
        self.fa.refs.append(Ref(src=owner, parts=parts, kind="call", line=call.lineno))


def _env_reads(node: ast.AST) -> list[str]:
    """Environment variables read inside a body: os.environ.get("X"), os.getenv("X"), os.environ["X"]."""
    out: list[str] = []
    for n in ast.walk(node):
        if isinstance(n, ast.Call) and tuple(_dotted(n.func) or ()) in ENV_READERS and n.args and (v := _const_str(n.args[0])) or isinstance(n, ast.Subscript) and tuple(_dotted(n.value) or ()) in {("os", "environ"), ("environ",)} and (v := _const_str(n.slice)):
            out.append(v)
    return out


def analyze(root: Path, rel: str, source: bytes) -> FileAnalysis:
    mod = module_name(rel)
    text = source.decode("utf-8", "replace")
    fa = FileAnalysis(path=rel, lang="python", tier=1, lines=text.count("\n") + 1, module_id=f"module:{mod}")
    fa.is_test_file = _is_test_path(rel)
    file_attrs = {"lines": fa.lines, "module": mod, "test_file": fa.is_test_file, "migration": is_migration_path(rel)}
    fa.nodes.append(Node(id=f"file:{rel}", type=NodeType.FILE, name=rel, path=rel, lang="python", tier=1, attrs=file_attrs))
    fa.nodes.append(Node(id=f"module:{mod}", type=NodeType.MODULE, name=mod, path=rel, lang="python", tier=1,
                         attrs={"test_module": fa.is_test_file}))
    fa.edges.append(Edge(src=f"file:{rel}", dst=f"module:{mod}", type=EdgeType.CONTAINS, path=rel))
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError as e:
        fa.parse_errors.append(f"{rel}:{e.lineno}: {e.msg}")
        return fa
    v = _Visitor(fa, mod, rel)
    v.visit(tree)
    if is_migration_path(rel):
        mid = f"migration:{rel}"
        fa.nodes.append(Node(id=mid, type=NodeType.MIGRATION, name=Path(rel).stem, path=rel, lang="python", tier=1))
        fa.edges.append(Edge(src=f"file:{rel}", dst=mid, type=EdgeType.CONTAINS, path=rel))
        for e in list(fa.edges):
            if e.type in (EdgeType.WRITES, EdgeType.READS) and e.src.startswith("symbol:"):
                fa.edges.append(Edge(src=mid, dst=e.dst, type=EdgeType.MIGRATES, path=rel, confidence=e.confidence))
    fa.exports = dict(v.local_defs)
    fa.mounts = _mounts(tree, mod, fa.imports)
    return fa


def _qualify(parts: list[str], mod: str, imports: dict[str, str]) -> str:
    if parts[0] in imports:
        return ".".join([imports[parts[0]], *parts[1:]])
    return ".".join([mod, *parts])


def _mounts(tree: ast.AST, mod: str, imports: dict[str, str]) -> list[list]:
    """Router mounts: `app.include_router(x.router, prefix="/api/x")` (FastAPI, prefixes compose) and
    `app.register_blueprint(bp, url_prefix="/x")` (Flask, a given url_prefix replaces the blueprint's own)."""
    out: list[list] = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("include_router", "register_blueprint") and n.args):
            continue
        owner, target = _dotted(n.func.value), _dotted(n.args[0])
        if not owner or not target:
            continue
        prefix = next((s for kw in n.keywords if kw.arg in ("prefix", "url_prefix") and (s := _const_str(kw.value)) is not None), None)
        replace = n.func.attr == "register_blueprint" and prefix is not None
        out.append([_qualify(owner, mod, imports), _qualify(target, mod, imports), prefix or "", replace])
    return out
