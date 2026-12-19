"""Deterministic pytest generation from graph facts and quality-package cases. Every test carries a qa-trace header and at
least one assertion that encodes the capability's policy; skeletons compile and run, full tests assert behaviour."""
from __future__ import annotations

import re
from typing import Any

from plugins._sdk.conventions import Identity, PytestConventions

SAMPLE_BY_NAME = [(re.compile(r"email", re.IGNORECASE), '"user@example.test"'), (re.compile(r"password|secret", re.IGNORECASE), '"pw-x"'),
                  (re.compile(r"amount|cents|price|total|quantity|count", re.IGNORECASE), "1000"), (re.compile(r"_id$|^id$", re.IGNORECASE), '"c1"'),
                  (re.compile(r"status", re.IGNORECASE), '"new"'), (re.compile(r"name|title", re.IGNORECASE), '"x"'), (re.compile(r"url", re.IGNORECASE), '"https://example.test"')]
SAMPLE_BY_TYPE = {"str": '"x"', "int": "1", "float": "1.0", "bool": "True", "list": "[]", "dict": "{}", "datetime": '"2026-01-01T00:00:00Z"'}
CREDENTIAL_FIELD = re.compile(r"password|passwd|secret|otp|credential|api_key|token", re.IGNORECASE)
WRONG_BY_TYPE = {"str": "123", "int": '"not-a-number"', "float": '"nan?"', "bool": '"maybe"'}


def sample_value(name: str, type_: str) -> str:
    for rx, v in SAMPLE_BY_NAME:
        if rx.search(name):
            if type_.startswith("int") and not v.strip('"').isdigit():
                return "1"
            if type_.startswith("str") and not v.startswith('"'):
                return '"x"'
            return v
    base = type_.replace(" | None", "").split("[", 1)[0]
    return SAMPLE_BY_TYPE.get(base, '"x"')


def sample_payload(model: dict[str, Any] | None) -> str:
    if not model:
        return "{}"
    items = [f'"{f}": {sample_value(f, model["field_types"].get(f, "str"))}' for f in model["fields"] if model.get("field_required", {}).get(f, True)]
    return "{" + ", ".join(items) + "}"


def invalid_payload(model: dict[str, Any] | None) -> str:
    if not model or not model["fields"]:
        return '{"unexpected": "value"}'
    f = model["fields"][0]
    t = model["field_types"].get(f, "str").replace(" | None", "").split("[", 1)[0]
    return "{" + f'"{f}": {WRONG_BY_TYPE.get(t, "None")}' + "}"


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:60]


def _headers(ident: Identity | None) -> str:
    return f", headers={ident.fixture}" if ident else ""


def _fixtures(*idents: Identity | None, client: str) -> str:
    names = [client] + [i.fixture for i in idents if i]
    seen: list[str] = []
    for n in names:
        if n not in seen:
            seen.append(n)
    return ", ".join(seen)


def _fill_path(path: str, params: list[str]) -> str:
    out = path
    for p in params:
        out = out.replace("{" + p + "}", "{" + slug(p) + "}")
    return out


def _creator_for(ep: dict[str, Any], endpoints: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A POST on the collection prefix of `ep` whose response carries an id (used to obtain a real path parameter)."""
    path = ep["path"]
    prefix = path.split("/{", 1)[0]
    for other in endpoints:
        if other["method"] == "POST" and other["path"] == prefix and other.get("body_model"):
            return other
    # /invoices/from-order/{order_id}: the parameter names the resource -> the POST that creates an order
    stem = re.sub(r"_?(id|uuid|key)$", "", (ep.get("path_params") or [""])[0]).lower()
    if stem:
        for other in endpoints:
            last = other["path"].rstrip("/").rsplit("/", 1)[-1].lower()
            if other["method"] == "POST" and not other.get("path_params") and other.get("body_model") and last in (stem, stem + "s", stem + "es"):
                return other
    return None


def _seeder_for(ep: dict[str, Any], endpoints: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A tenant-scoped POST (no path params, JSON body) that writes one of the tables `ep` reads: used to arrange rows per tenant."""
    # the resource this endpoint serves = tables nearest to its handler; tables touched by shared dependencies (sessions, users) are not it
    reads = set(ep.get("primary_tables") or ep.get("tables_read") or [])
    if not reads:
        return None
    cands = [o for o in endpoints if o["method"] == "POST" and not o.get("path_params") and o.get("body_model") and o.get("tenant_scoped")
             and reads & set(o.get("tables_written") or [])]
    # prefer open endpoints (no role restriction), then the one touching the fewest tables (most direct writer)
    cands.sort(key=lambda o: (bool(o.get("roles")), len(o.get("tables_written") or [])))
    return cands[0] if cands else None


TEST_USER_FIXTURE = "qa_test_user"
NO_POOL_CONFTEST = '''# In-process tests send each request through its own event loop, so pooled async database connections
# would outlive the loop that opened them ("Event loop is closed"). Engines created while these tests run do not pool connections;
# the product's own configuration is unchanged.
import sqlalchemy.ext.asyncio as _qa_sa_async
from sqlalchemy.pool import NullPool as _QaNullPool

_qa_create_async_engine = _qa_sa_async.create_async_engine
_QA_POOL_ARGS = ("pool_size", "max_overflow", "pool_timeout", "pool_recycle", "pool_use_lifo")


def _qa_unpooled_engine(*args, **kwargs):
    for k in _QA_POOL_ARGS:
        kwargs.pop(k, None)
    kwargs["poolclass"] = _QaNullPool
    return _qa_create_async_engine(*args, **kwargs)


_qa_sa_async.create_async_engine = _qa_unpooled_engine
'''


def harness_conftest(conv: PytestConventions) -> str | None:
    """The generated folder's conftest, shared by template and model-written files: a `client` fixture on the app when the project
    has none (its lifespan, with schedulers and workers, is not started), the configured test identity, and unpooled async database
    engines when the project uses SQLAlchemy's async engine. None when there is nothing to provide."""
    parts: list[str] = []
    reqs = " ".join(conv.requirements).lower()
    if "sqlalchemy" in reqs and any(d in reqs for d in ("asyncpg", "aiosqlite", "asyncmy", "aiomysql", "psycopg", "[asyncio]")):
        parts.append(NO_POOL_CONFTEST)
    fixtures = ""
    if not conv.client_fixture and conv.app_import:
        fixtures += ("@pytest.fixture\ndef client():\n"
                     "    \"\"\"In-process by default; against the started product over HTTP when the run is at service level.\"\"\"\n"
                     "    import os\n    if os.environ.get(\"QA_TEST_LEVEL\") == \"service\":\n"
                     "        import httpx\n        with httpx.Client(base_url=os.environ[\"QA_BASE_URL\"], timeout=30) as c:\n            yield c\n        return\n"
                     "    from fastapi.testclient import TestClient\n"
                     f"    {conv.app_import}\n    yield TestClient({conv.app_import.rsplit(' ', 1)[-1]}, raise_server_exceptions=False)\n\n\n")
    for ident in conv.identities:
        if ident.fixture.startswith("qa_user_"):
            env = "QA_IDENTITY_" + ident.fixture[len("qa_user_"):].upper()
            who = ", ".join(x for x in [f"role {ident.role}" if ident.role else "", f"tenant {ident.tenant}" if ident.tenant else ""] if x)
            fixtures += (f"@pytest.fixture\ndef {ident.fixture}():\n    \"\"\"Configured test identity{(' (' + who + ')') if who else ''}.\"\"\"\n"
                         f"    import os\n    value = os.environ.get(\"{env}\")\n"
                         f"    if not value:\n        pytest.skip(\"identity {ident.fixture[8:]} is not configured\")\n"
                         "    return {os.environ.get(\"QA_IDENTITY_HEADER_NAME\", \"Authorization\"): value}\n\n\n")
    if conv.seed and conv.app_import:
        fixtures += _seed_fixture(conv)
    if conv.mailbox:
        fixtures += MAILBOX_FIXTURE
    if any(i.fixture == TEST_USER_FIXTURE for i in conv.identities):
        fixtures += (f"@pytest.fixture\ndef {TEST_USER_FIXTURE}():\n    \"\"\"The product's configured test identity (service.auth.token).\"\"\"\n"
                     "    import os\n    value = os.environ.get(\"QA_AUTH_HEADER_VALUE\")\n"
                     "    if not value:\n        pytest.skip(\"no test identity configured (service.auth.token)\")\n"
                     "    return {os.environ.get(\"QA_AUTH_HEADER_NAME\", \"Authorization\"): value}\n")
    if fixtures:
        parts.append("import pytest\n\n\n" + fixtures)
    if not parts:
        return None
    return '"""Generated by qa-agents: shared fixtures for the generated tests."""\n' + "\n\n".join(parts)


MAILBOX_FIXTURE = '''@pytest.fixture
def qa_mailbox():
    """The SMTP simulator's mailbox (a dependency of kind smtp): captured messages and fault injection. Cleared before each test."""
    import os

    import httpx
    url = os.environ.get("QA_MAILBOX_URL")
    if not url:
        pytest.skip("no SMTP simulator in this run (add a dependency of kind smtp)")

    class Mailbox:
        def messages(self, to=None):
            return httpx.get(f"{url}/api/messages", params={"to": to} if to else None, timeout=10).json()

        def wait_for(self, to=None, count=1, timeout=10.0):
            import time
            deadline = time.time() + timeout
            while time.time() < deadline:
                got = self.messages(to)
                if len(got) >= count:
                    return got
                time.sleep(0.2)
            return self.messages(to)

        def faults(self, **rules):
            return httpx.post(f"{url}/api/faults", json=rules, timeout=10).json()

        def clear(self):
            httpx.delete(f"{url}/api/messages", timeout=10)

    box = Mailbox()
    box.clear()
    box.faults()
    return box


'''


def _seed_fixture(conv: PytestConventions) -> str:
    """A session fixture that creates the product's declared test data through its own API before any test runs (config `seed`):
    each step calls an endpoint as one identity and can save a field of the response (`{name}` placeholders reuse saved values).
    A failing step fails every test with "seed failed", which the classifier reports as a data problem, not a product defect."""
    import json as _json
    steps = _json.dumps(conv.seed)
    app_name = conv.app_import.rsplit(" ", 1)[-1]
    return f'''@pytest.fixture(scope="session", autouse=True)
def qa_seed():
    """Known test data, created once per run from the product's seed steps; returns the saved values (ids)."""
    import os
    if os.environ.get("QA_TEST_LEVEL") == "service":
        import httpx
        client = httpx.Client(base_url=os.environ["QA_BASE_URL"], timeout=30)
    else:
        from fastapi.testclient import TestClient
        {conv.app_import}
        client = TestClient({app_name}, raise_server_exceptions=False)
    header = os.environ.get("QA_IDENTITY_HEADER_NAME", "Authorization")
    saved = {{}}
    for i, step in enumerate({steps}):
        method, path = str(step.get("call", "")).split(" ", 1)
        path = path.format(**saved)
        ident = os.environ.get("QA_IDENTITY_" + "".join(c if c.isalnum() else "_" for c in str(step.get("as", "")).lower()).strip("_").upper())
        headers = {{header: ident}} if ident else {{}}
        r = client.request(method, path, json=step.get("json"), headers=headers)
        if r.status_code >= 400:
            raise RuntimeError(f"seed failed at step {{i + 1}} ({{method}} {{path}} as {{step.get('as', 'anonymous')}}): {{r.status_code}} {{r.text[:300]}}")
        if step.get("save"):
            body = r.json()
            saved[step["save"]] = body.get(step.get("field", "id")) if isinstance(body, dict) else body
    return saved


'''


GenOut = tuple[str, str, dict[str, Any]]


def gen_case(case: dict[str, Any], ep: dict[str, Any], endpoints: list[dict[str, Any]], conv: PytestConventions, mode: str) -> GenOut | list[GenOut] | None:
    """Returns (test function name, source, meta), a list of them when one case yields several tests, or None when no template applies."""
    client = conv.client_fixture or "client"
    cap = case["capability_id"]
    priv = conv.most_privileged()
    method, path, params = ep["method"].lower(), ep["path"], ep.get("path_params", [])
    body = ep.get("body_model")
    name_base = f"{method}_{slug(path) or 'root'}"
    trace = f"# qa-trace: case={case['id']} capability={cap} nodes={ep['id']}"
    meta = {"case_id": case["id"], "capability_id": cap, "node_ids": [ep["id"]], "policy": cap in POLICY_CAPS}
    setup = ""
    filled = _fill_path(path, params)
    creator = _creator_for(ep, endpoints) if params else None
    if params:
        if creator and priv:
            setup = (f"    created = {client}.post(\"{creator['path']}\", json={sample_payload(creator['body_model'])}{_headers(priv)})\n"
                     f"    assert created.status_code in (200, 201), created.text\n"
                     f"    {slug(params[0])} = created.json()[\"id\"]\n")
            for p in params[1:]:
                setup += f"    {slug(p)} = {sample_value(p, 'str')}\n"
        else:
            for p in params:
                setup += f"    {slug(p)} = {sample_value(p, 'str')}  # TODO: replace with a fixture-created {p}\n"
    call = f"{client}.{method}(f\"{filled}\"" if params else f"{client}.{method}(\"{path}\""
    body_arg = f", json={sample_payload(body)}" if body and method in ("post", "put", "patch") else ""

    if cap in ("tenant_isolation", "multi_tenant_data"):
        pair = conv.two_tenants()
        if not pair or not ep.get("tenant_scoped") or method != "get" or params:
            return None
        a, b = pair
        fn = f"test_{name_base}_tenant_isolation"
        seeder = _seeder_for(ep, endpoints)
        arrange = ""
        if seeder is not None:
            payload = sample_payload(seeder["body_model"])
            arrange = (f"    # arrange: one row per tenant via {seeder['method']} {seeder['path']} (writes {', '.join(seeder['tables_written'])})\n"
                       f"    for hdrs in ({a.fixture}, {b.fixture}):\n"
                       f"        seeded = {client}.post(\"{seeder['path']}\", json={payload}, headers=hdrs)\n"
                       f"        assert seeded.status_code in (200, 201), f\"arrange failed: {{seeded.status_code}} {{seeded.text[:200]}}\"\n")
            meta["arranged_via"] = seeder["id"]
        src = f'''{trace}
def {fn}({_fixtures(a, b, client=client)}):
    """Two tenants must never see each other's rows (cross-tenant leak check)."""
{arrange}    ra = {client}.get("{path}", headers={a.fixture})
    rb = {client}.get("{path}", headers={b.fixture})
    assert ra.status_code == 200 and rb.status_code == 200, (ra.text, rb.text)
    rows_a, rows_b = _rows(ra), _rows(rb)
    assert rows_a is not None and rows_b is not None, "response is neither JSON nor CSV"
    assert rows_a or rows_b, "no rows for either tenant: isolation check would be vacuous (seed data or arrange step missing)"
    assert not (rows_a & rows_b), f"rows visible to both tenants: {{sorted(rows_a & rows_b)[:3]}}"
    assert ra.text != rb.text or not rows_a, "identical export for two tenants"
'''
        header = ep.get("tenant_header")
        if not header:
            return fn, src, meta
        fn2 = f"test_{name_base}_refuses_foreign_tenant_header"
        src2 = f'''{trace}
def {fn2}({_fixtures(a, client=client)}):
    """The product selects tenants with `{header}`: a value that is not the caller's own tenant must be refused, never served."""
    r = {client}.get("{path}", headers={{**{a.fixture}, "{header}": "tenant-not-mine-7f3a"}})
    assert r.status_code in (400, 403, 404), f"foreign {header} accepted: {{r.status_code}} {{r.text[:200]}}"
'''
        return [(fn, src, meta), (fn2, src2, {**meta, "policy": True})]
    if cap == "authentication":
        if not ep.get("authenticated"):
            return None
        fn = f"test_{name_base}_requires_authentication"
        src = f'''{trace}
def test_{name_base}_requires_authentication({client}):
    r = {call}{body_arg})
    assert r.status_code in (401, 403), f"unauthenticated request accepted: {{r.status_code}}"
'''
        return fn, src.replace(f"def test_{name_base}_requires_authentication({client}):", f"def {fn}({_fixtures(client=client)}):") if setup else src, meta
    if cap == "authorization":
        roles = ep.get("roles") or []
        weaker = conv.with_role_not_in(roles) if roles else None
        if not roles or weaker is None:
            return None
        fn = f"test_{name_base}_forbids_role_{weaker.role}"
        setup_w = setup.replace(_headers(priv), _headers(weaker)) if setup else ""
        src = f'''{trace}
def {fn}({_fixtures(weaker, client=client)}):
    """Roles allowed: {', '.join(roles)}; a {weaker.role} must be refused."""
{setup_w}    r = {call}{body_arg}, headers={weaker.fixture})
    assert r.status_code == 403, f"role {weaker.role} was not refused: {{r.status_code}} {{r.text[:200]}}"
'''
        return fn, src, meta
    if cap in ("negative", "boundary", "fuzz"):
        if method not in ("post", "put", "patch") or not body:
            return None
        fn = f"test_{name_base}_rejects_invalid_payload"
        src = f'''{trace}
def {fn}({_fixtures(priv, client=client)}):
{setup}    r = {call}, json={invalid_payload(body)}{_headers(priv)})
    assert r.status_code in (400, 422), f"invalid payload accepted: {{r.status_code}}"
    r2 = {call}, json={{}}{_headers(priv)})
    assert r2.status_code in (400, 422), f"empty payload accepted: {{r2.status_code}}"
'''
        return fn, src, meta
    if cap in ("contract", "api_consumer_impact", "backward_compatibility"):
        fields = ep.get("response_fields") or []
        if method != "get" or not fields:
            return None
        fn = f"test_{name_base}_response_contract"
        src = f'''{trace}
def {fn}({_fixtures(priv, client=client)}):
    """Fields consumed by clients must stay present: {', '.join(fields)}."""
{setup}    r = {call}{_headers(priv)})
    assert r.status_code == 200, r.text
    data = r.json()
    items = data.get("items") if isinstance(data, dict) and "items" in data else (data if isinstance(data, list) else [data])
    expected = {set(fields)!r}
    for item in items[:5]:
        missing = expected - set(item)
        assert not missing, f"contract fields missing from response: {{sorted(missing)}}"
'''
        return fn, src, meta
    if cap == "feature_flag_states":
        flags = [n.split(":", 1)[1] for n in case.get("node_ids", []) if n.startswith("flag:")]
        mod = case.get("flag_module")
        if not flags or not mod:
            return None
        fn = f"test_{name_base}_under_flag_states"
        src = f'''{trace}
@pytest.mark.parametrize("state", [True, False])
def {fn}({_fixtures(priv, client=client)}, monkeypatch, state):
    """Both states of {', '.join(flags)} must keep the endpoint healthy."""
    import {mod} as flags_module
{setup}    for flag in {flags!r}:
        monkeypatch.setitem(flags_module.DEFAULTS, flag, state)
    r = {call}{body_arg}{_headers(priv)})
    assert r.status_code < 500, f"flag state {{state}} broke the endpoint: {{r.status_code}} {{r.text[:200]}}"
    assert r.status_code in (200, 201, 204, 404, 422), r.status_code
'''
        return fn, src, meta
    # a public credential endpoint cannot have a synthesized happy path (no known credentials): assert that bad credentials are refused instead
    if method == "post" and body and not ep.get("authenticated") and any(CREDENTIAL_FIELD.search(f) for f in body["fields"]):
        fn = f"test_{name_base}_rejects_bad_credentials"
        src = f'''{trace}
def {fn}({client}):
    """Credential endpoint: unknown credentials must be refused, never accepted or crash."""
    r = {call}, json={sample_payload(body)})
    assert r.status_code in (400, 401, 403, 422), f"bad credentials were not refused: {{r.status_code}} {{r.text[:200]}}"
'''
        return fn, src, {**meta, "policy": True}
    # default: happy path (api / smoke / regression / unit / integration / idempotency ...)
    fn = f"test_{name_base}_{slug(cap)}"
    idem = ""
    sig_text = " ".join([case.get("title", ""), *case.get("preconditions", []), case.get("requirement_text", "")]).lower()
    if cap == "api_security" and method in ("post", "put", "patch") and re.search(r"signature|hmac|secret", sig_text):
        # signed requests (webhooks, payment callbacks): unsigned and forged requests must be refused. When the case is about a missing
        # secret, the test environment is the one without it configured, so the same refusal is what "fail closed" means.
        named = re.findall(r"\b((?:x-)?[a-z0-9-]*signature[a-z0-9-]*)\s+header", sig_text)
        headers = sorted({*named, "x-signature", "x-hub-signature-256", "stripe-signature", "x-razorpay-signature"})
        payload = sample_payload(body) if body else '{"event": "qa.forged", "payload": {}}'
        closed = "not configured" in sig_text or "fail closed" in sig_text
        fn = f"test_{name_base}_{'fails_closed_without_secret' if closed else 'rejects_unsigned_and_forged'}"
        meta = {**meta, "policy": True}   # a security requirement: a failure here is a defect, not a guess about expected output
        forged = "{" + ", ".join(f'"{h}": "qa-forged-signature"' for h in headers) + "}"
        src = f'''{trace}
def {fn}({client}):
    """{case['title'][:150]}. Unsigned and forged requests must be refused (4xx){' even when no signing secret is configured' if closed else ''}."""
    r = {call}, json={payload})
    assert 400 <= r.status_code < 500, f"accepted without a signature: {{r.status_code}} {{r.text[:200]}}"
    r = {call}, json={payload}, headers={forged})
    assert 400 <= r.status_code < 500, f"accepted with a forged signature: {{r.status_code}} {{r.text[:200]}}"
'''
        return fn, src, meta
    if cap == "idempotency" and method in ("post", "put"):
        idem = f'''    r_again = {call}{body_arg}{_headers(priv)})
    assert r_again.status_code in (200, 201, 204, 409), f"repeat request failed unexpectedly: {{r_again.status_code}}"
'''
    unresolved = [p for p in (params if not (creator and priv) else params[1:])]
    if unresolved:
        # a path parameter we could not obtain from a creator endpoint: only server errors are asserted, and the test says so
        meta["unresolved_params"] = unresolved
        src = f'''{trace}
def {fn}({_fixtures(priv, client=client)}):
    """Path parameter(s) {', '.join(unresolved)} are placeholders: this asserts the endpoint handles them without a server error. Refine with fixture data."""
{setup}    r = {call}{body_arg}{_headers(priv)})
    assert r.status_code < 500, f"server error for placeholder path parameters: {{r.status_code}} {{r.text[:200]}}"
'''
        return fn, src, meta
    expected = "(200, 201, 204)" if mode == "full" else "(200, 201, 204, 404)"
    src = f'''{trace}
def {fn}({_fixtures(priv, client=client)}):
{setup}    r = {call}{body_arg}{_headers(priv)})
    assert r.status_code in {expected}, f"unexpected status {{r.status_code}}: {{r.text[:200]}}"
    assert r.status_code != 500
{idem}'''
    return fn, src, meta


POLICY_CAPS = {"tenant_isolation", "multi_tenant_data", "authentication", "authorization", "negative", "boundary", "contract", "api_consumer_impact",
               "backward_compatibility", "feature_flag_states", "idempotency"}

HELPERS = '''
def _rows(response):
    """Rows of a JSON list / page or a CSV body, as a set of hashable row representations."""
    ctype = response.headers.get("content-type", "")
    if "json" in ctype:
        data = response.json()
        items = data.get("items", []) if isinstance(data, dict) else data
        return {repr(sorted(i.items())) if isinstance(i, dict) else repr(i) for i in items}
    lines = [ln for ln in response.text.splitlines() if ln.strip()]
    return set(lines[1:]) if lines else set()
'''


def render_file(sources: list[str], conv: PytestConventions, needs_pytest: bool) -> str:
    """Shared fixtures (client, the configured test user) live in the generated folder's conftest (`harness_conftest`)."""
    head = ['"""Generated by qa-agents (pytest plugin). Review before merging; every test states the capability it protects."""',
            "from __future__ import annotations", ""]
    if needs_pytest:
        head.append("import pytest")
        head.append("")
    return "\n".join(head) + HELPERS + "\n\n" + "\n\n".join(s.rstrip() + "\n" for s in sources)


# -- tenancy & authorization matrix ------------------------------------------------------------------------
def gen_tenancy_matrix(endpoints: list[dict[str, Any]], conv: PytestConventions) -> list[GenOut]:
    """Every tenant-scoped endpoint x every identity class the product distinguishes: own tenant (served), another tenant (never the
    other tenant's rows), spoofed tenant header (refused), anonymous (refused), and each role the endpoint does not allow (refused).
    Generated for the whole product, not only the impacted endpoints, when tenant isolation is mandatory for the change."""
    client = conv.client_fixture or "client"
    pair = conv.two_tenants()
    priv = conv.most_privileged()
    out: list[GenOut] = []
    scoped = [e for e in endpoints if e.get("authenticated") and (e.get("tenant_scoped") or e.get("roles"))]
    for ep in scoped:
        method, path, params = ep["method"].lower(), ep["path"], ep.get("path_params", [])
        name_base = f"{method}_{slug(path) or 'root'}"
        trace = f"# qa-trace: capability=tenant_isolation matrix=1 nodes={ep['id']}"
        meta = {"case_id": None, "capability_id": "tenant_isolation", "node_ids": [ep["id"]], "policy": True, "matrix": "tenancy"}
        body = ep.get("body_model")
        body_arg = f", json={sample_payload(body)}" if body and method in ("post", "put", "patch") else ""
        object_less = False
        if params and not (_creator_for(ep, endpoints) and priv):
            # no way to obtain a real object: the identity rows that need none (anonymous) still run, on a placeholder id
            object_less = True
            setup_tpl = "".join(f"    {slug(p)} = \"qa-placeholder-{i}\"\n" for i, p in enumerate(params))
            call = f"{client}.{method}(f\"{_fill_path(path, params)}\"{body_arg}"
        elif params:
            creator = _creator_for(ep, endpoints)
            filled = _fill_path(path, params)
            setup_tpl = (f"    created = {client}.post(\"{creator['path']}\", json={sample_payload(creator['body_model'])}, headers=OWNER)\n"
                         f"    assert created.status_code in (200, 201), created.text\n    {slug(params[0])} = created.json()[\"id\"]\n"
                         + "".join(f"    {slug(p)} = {sample_value(p, 'str')}\n" for p in params[1:]))
            call = f"{client}.{method}(f\"{filled}\"{body_arg}"
        else:
            setup_tpl, call = "", f"{client}.{method}(\"{path}\"{body_arg}"
        if ep.get("tenant_scoped") and pair and not object_less:
            a, b = pair
            fn = f"test_matrix_{name_base}_other_tenant_sees_nothing_of_mine"
            if params:
                # an object created by tenant A must not be reachable by tenant B
                src = f'''{trace}
def {fn}({_fixtures(a, b, client=client)}):
    """Tenancy matrix: a {method.upper()} on tenant A's object by tenant B must be refused or not found, never served."""
    OWNER = {a.fixture}
{setup_tpl}    r = {call}, headers={b.fixture})
    assert r.status_code in (403, 404), f"tenant B reached tenant A's object: {{r.status_code}} {{r.text[:200]}}"
'''
            elif method == "get":
                src = f'''{trace}
def {fn}({_fixtures(a, b, client=client)}):
    """Tenancy matrix: rows served to tenant A and tenant B never overlap."""
    ra = {client}.get("{path}", headers={a.fixture})
    rb = {client}.get("{path}", headers={b.fixture})
    assert ra.status_code < 500 and rb.status_code < 500, (ra.status_code, rb.status_code)
    rows_a, rows_b = _rows(ra), _rows(rb)
    assert not (rows_a & rows_b), f"rows visible to both tenants: {{sorted(rows_a & rows_b)[:3]}}"
'''
            else:
                src = ""
            if src:
                out.append((fn, src, meta))
            header = ep.get("tenant_header")
            if header:
                fn2 = f"test_matrix_{name_base}_refuses_spoofed_tenant_header"
                out.append((fn2, f'''{trace}
def {fn2}({_fixtures(a, client=client)}):
    """Tenancy matrix: `{header}` naming a tenant that is not the caller's own is refused."""
    OWNER = {a.fixture}
{setup_tpl}    r = {call}, headers={{**{a.fixture}, "{header}": "tenant-not-mine-7f3a"}})
    assert r.status_code in (400, 403, 404), f"spoofed tenant header accepted: {{r.status_code}} {{r.text[:200]}}"
''', meta))
        if ep.get("authenticated") or ep.get("tenant_scoped"):
            fn3 = f"test_matrix_{name_base}_anonymous_refused"
            setup_anon = setup_tpl.replace("headers=OWNER", f"headers={priv.fixture}") if priv else setup_tpl
            out.append((fn3, f'''{trace}
def {fn3}({_fixtures(priv, client=client) if params and not object_less else client}):
    """Tenancy matrix: no credentials, no data."""
{setup_anon}    r = {call})
    assert r.status_code in (401, 403), f"anonymous request served: {{r.status_code}}"
''', {**meta, "capability_id": "authentication"}))
        roles = ep.get("roles") or []
        if roles and not object_less:
            for ident in conv.identities:
                if not ident.role or ident.role in roles:
                    continue
                fn4 = f"test_matrix_{name_base}_role_{slug(ident.role)}_refused"
                setup_r = setup_tpl.replace("headers=OWNER", f"headers={priv.fixture}") if priv else setup_tpl
                out.append((fn4, f'''{trace}
def {fn4}({_fixtures(priv, ident, client=client)}):
    """Authorization matrix: allowed roles {', '.join(roles)}; role {ident.role} must get 403."""
{setup_r}    r = {call}, headers={ident.fixture})
    assert r.status_code == 403, f"role {ident.role} was not refused: {{r.status_code}} {{r.text[:200]}}"
''', {**meta, "capability_id": "authorization"}))
    return out
