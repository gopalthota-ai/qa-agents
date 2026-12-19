"""Requirement-driven quality engineering: extract, review, map, design and trace.

Deterministic by design. A model (when reachable) may add acceptance criteria, questions and test cases, and may reject
links as unrelated, but it can never create coverage on its own: every requirement-to-test link passes `relevance()`.

1. `extract()`      numbered/bulleted items stay whole ("R1. ... Other roles must receive 403." is one requirement)
2. `review()`       tags, facts (roles, status codes, limits, durations), Given/When/Then criteria, ambiguities, questions
3. `map_to_code()`  explicit endpoints in the text, identifier matches, then retrieval, each checked by `relevance()`
4. `design_cases()` cases per acceptance criterion and boundary, traced to exactly the requirement they come from
5. `trace()`        semantic audit: every link (case, existing test, code) is RELEVANT, WEAK or UNRELATED; coverage counts
                    RELEVANT links only; unrelated links are removed and reported
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from qa_core.schemas.planning import Requirement, RequirementTrace, TestCase, Trace, TraceLink

# -- extraction -----------------------------------------------------------------------------------------
ITEM_START = re.compile(r"^\s*(?:(?P<label>[A-Z]{1,5}-?\d+(?:\.\d+)?)[.):]|(?P<num>\d{1,3})[.)]|(?P<bullet>[-*•]))\s+(?P<text>\S.*)$")
HEADING = re.compile(r"^\s*(#{1,6}\s|[A-Z][\w /&-]{0,60}:\s*$)")
MODAL = re.compile(r"\b(must|shall|should|will|may|can(?:not)?|only|never|always|requires?|need(?:s)? to|is (?:not )?allowed|are (?:not )?allowed|applies?)\b", re.IGNORECASE)
SENTENCE = re.compile(r"[^.\n]*\b(shall|must|should|needs? to|required|will|only|never|always)\b[^.\n]*[.\n]", re.IGNORECASE)


def _clean(s: str) -> str:
    return " ".join(s.split()).strip()


def split_items(text: str) -> list[tuple[str | None, str]]:
    """List items (labelled `PL-1.`, numbered `1.`, bulleted `-`) with their continuation lines; falls back to modal sentences."""
    items: list[tuple[str | None, str]] = []
    cur: list | None = None

    def flush() -> None:
        nonlocal cur
        if cur and cur[1].strip():
            items.append((cur[0], _clean(cur[1])))
        cur = None

    for line in text.splitlines():
        if line.lstrip().startswith("|") or HEADING.match(line):
            flush()
            continue
        m = ITEM_START.match(line)
        if m:
            flush()
            cur = [m.group("label"), m.group("text")]
        elif not line.strip():
            flush()
        elif cur is not None:
            cur[1] += " " + line.strip()
    flush()
    # an explicitly labelled item (PL-1, R3) is a requirement by declaration; unlabelled bullets need a modal verb or a number
    kept = [(lbl, t) for lbl, t in items if len(t.split()) >= 4 and (lbl or MODAL.search(t) or re.search(r"\d", t))]
    if kept:
        return kept
    out, seen = [], set()
    for m in SENTENCE.finditer(text):
        s = _clean(m.group(0)).strip(" .")
        if len(s) >= 25 and s.lower() not in seen and not s.startswith(("#", "|")):
            seen.add(s.lower())
            out.append((None, s))
    return out


# -- review: tags, facts, criteria, ambiguities ---------------------------------------------------------
TAGS: dict[str, re.Pattern] = {
    "authorization": re.compile(r"\b(roles?|operators?|admins?|permissions?|authori[sz]\w*|403|forbidden|reviewer|viewer|only (?:the )?(?:project )?owner)\b", re.IGNORECASE),
    "authentication": re.compile(r"\b(log ?in|login|token|authenticat\w*|401|sign[- ]?in|session)\b", re.IGNORECASE),
    "tenant_isolation": re.compile(r"\b(tenants?|other (?:users?|customers?)|another user|no other customer|own (?:projects?|data|subscription|objects?)|"
                                   r"belong(?:s|ing)? to|their own|owner of)\b", re.IGNORECASE),
    "compatibility": re.compile(r"\b(backwards?[- ]compat\w*|compatib\w*|existing (?:columns?|clients?|format|fields?|api)|deprecat\w*)\b", re.IGNORECASE),
    "performance": re.compile(r"\b(complete[sd]? within|within \d[\d,.]*\s*(?:ms|milliseconds?|seconds?|minutes?|s)\b|p9\d|percentile|latency|throughput|"
                              r"per second|response time)\b", re.IGNORECASE),
    "schedule": re.compile(r"\b(every \d+ (?:minutes?|hours?|days?)|once at startup|weekly|daily|nightly|regularly)\b", re.IGNORECASE),
    "idempotency": re.compile(r"\b(twice|at most once|exactly once|duplicates?|again|more than once|once per|same \w+ (?:event )?twice)\b", re.IGNORECASE),
    "concurrency": re.compile(r"\b(at a time|concurren\w*|simultaneous\w*|parallel|overlap|one instance|single instance|exactly one)\b", re.IGNORECASE),
    "failure": re.compile(r"\b(fails?|failure|times? out|timeout|errors?|unavailable|returns nothing|is lost|not lost)\b", re.IGNORECASE),
    "limit": re.compile(r"\b(limits?|caps?|at most\s+[\d,]+|no more than|up to|maximum|more than|or fewer|exceed\w*)\b", re.IGNORECASE),
    "state": re.compile(r"\b(status|pending|approved?|expire[sd]?|scheduled?|state|falls? back|upgrade[sd]?)\b", re.IGNORECASE),
    "compliance": re.compile(r"\b(disclos\w*|spam|deceiv\w*|fake|claim to be|quality gate|posing)\b", re.IGNORECASE),
    "security": re.compile(r"\b(signature|hmac|secret|rate[- ]limit\w*|forged|verif(?:y|ied|ication)|public \w+ endpoint)\b", re.IGNORECASE),
    "ai": re.compile(r"\b(llm|ai|model|draft(?:s)?|generated|prompt)\b", re.IGNORECASE),
    "ui": re.compile(r"\b(page|screen|settings|shows?|display\w*|mobile|button|look good)\b", re.IGNORECASE),
}
KIND_ORDER = ["performance", "security", "tenant_isolation", "authorization", "authentication", "compatibility", "compliance", "concurrency",
              "idempotency", "failure", "limit", "state", "schedule", "ui"]
VAGUE = {
    r"\bregularly\b": "Regularly: how often exactly (day, time, timezone)?",
    r"\btimely\b|\bin a timely manner\b": "Timely: what is the deadline in minutes or hours?",
    r"\bmost relevant\b|\brelevant\b": "Relevant: ranked by what (score, recency) and how many items?",
    r"\buseful\b": "Useful: which items or metrics exactly?",
    r"\bsome\b": "'Some': which ones, and how many?",
    r"\bsomehow\b": "'Somehow': through which mechanism (link, setting, both), and what is the default?",
    r"\bfast\b|\bquick(?:ly)?\b": "Fast: what is the numeric target and under what load?",
    r"\blooks? good\b|\bnice\b|\buser[- ]friendly\b|\bintuitive\b": "Looks good: what is the acceptance check (devices, layout, accessibility)?",
    r"\bmaybe\b|\bpossibly\b|\bperhaps\b": "'Maybe': is this in scope for this release or not?",
    r"\bappropriate\b|\breasonable\b|\bas needed\b|\betc\.?": "Undefined term: what exactly is expected?",
    r"\bmore content\b|\bmore features\b": "More for paid users: what exactly differs per plan?",
    r"\bstay engaged\b|\bengagement\b": "Engagement goal: which measurable outcome shows success?",
}
SUBJECT = re.compile(r"\b(?:a|an|the|every|each)\s+([a-z][a-z -]{2,30}?)\s+(?:must|may|can|is|are|should|shall|will|receives?|gets?)\b", re.IGNORECASE)


@dataclass
class Facts:
    codes: list[str] = field(default_factory=list)
    roles: list[str] = field(default_factory=list)
    thresholds: list[tuple[str, int]] = field(default_factory=list)   # ("min", 70) "70 or more"; ("max", 400) "400 or fewer"
    durations: list[str] = field(default_factory=list)
    volumes: list[str] = field(default_factory=list)
    percentile: str | None = None
    endpoints: list[str] = field(default_factory=list)


def facts_of(text: str) -> Facts:
    f = Facts()
    f.codes = sorted(set(re.findall(r"\b(4\d\d|5\d\d|2\d\d)\b", text)))
    f.roles = sorted({m.lower() for m in re.findall(r"\b(\w+(?: \w+)?) role\b", text, re.IGNORECASE) if m.lower() not in ("the", "a", "their")}
                     | {m.lower() for m in re.findall(r"\b(operators?|reviewers?|viewers?|owners?)\b", text, re.IGNORECASE)})
    for m in re.finditer(r"\b([\d,]+)\s+or more\b|\bat least\s+([\d,]+)\b", text, re.IGNORECASE):
        f.thresholds.append(("min", int((m.group(1) or m.group(2)).replace(",", ""))))
    for m in re.finditer(r"\b([\d,]+)\s+(?:characters\s+)?or fewer\b|\bat most\s+(?:the latest\s+)?([\d,]+)\b|\bup to\s+([\d,]+)\b|\bno more than\s+([\d,]+)\b", text, re.IGNORECASE):
        f.thresholds.append(("max", int(next(g for g in m.groups() if g).replace(",", ""))))
    f.durations = re.findall(r"\b(?:within|in under|under)\s+([\d.,]+\s*(?:ms|milliseconds?|seconds?|minutes?|hours?|s))\b", text, re.IGNORECASE)
    f.durations += [f"{m} hours" for m in re.findall(r"\bolder than\s+(\d+)\s+hours?\b", text, re.IGNORECASE)]
    f.volumes = re.findall(r"\b([\d,]{3,})\s+([a-z]+(?: [a-z]+)?)\b", text)
    f.volumes = [f"{n} {w}" for n, w in f.volumes if not re.match(r"(or|and|to|per)\b", w)]
    m = re.search(r"\b(\d{2})(?:st|nd|rd|th)\s+percentile\b|\bp(\d{2})\b", text, re.IGNORECASE)
    f.percentile = f"p{m.group(1) or m.group(2)}" if m else None
    f.endpoints = re.findall(r"\b(GET|POST|PUT|PATCH|DELETE)\s+(/[\w/{}.-]+)", text)
    f.endpoints = [f"{a} {b}" for a, b in f.endpoints]
    return f


def tags_of(text: str) -> list[str]:
    return [t for t, rx in TAGS.items() if rx.search(text)]


def kind_of(tags: list[str]) -> str:
    return next((k for k in KIND_ORDER if k in tags), "functional")


def _action(req: Requirement) -> str:
    eps = [n.split(":", 1)[1] for n in req.mapped_nodes if n.startswith("endpoint:")][:2]
    if eps:
        return "call " + " / ".join(eps)
    m = re.search(r"\b(?:to|can|may|must not be able to|must)\s+(create|add|export|view|read|change|delete|cancel|subscribe|approve|reject|schedule|"
                  r"call|access|receive|seed|run|send|fetch|process)\b([^.,;]{0,40})", req.text, re.IGNORECASE)
    return f"{m.group(1).lower()}{m.group(2).rstrip()}" if m else "perform the action in the requirement"


def acceptance_criteria(req: Requirement, tags: list[str], f: Facts) -> list[str]:
    act = _action(req)
    out: list[str] = []
    code = next((c for c in f.codes if c.startswith("4")), None)
    if "authorization" in tags:
        role = next((r for r in f.roles if r not in ("owner", "owners")), None)
        who = f"the {role} role" if role else "permission for it"
        out.append(f"Given a user with {who}, when they {act}, then the request succeeds.")
        out.append(f"Given a signed-in user without {who}, when they {act}, then the request is refused with {code or '403'} and nothing changes.")
    if "authentication" in tags:
        out.append(f"Given a request without a valid login token, when it tries to {act}, then it receives 401" +
                   (", and this holds in every environment except local development." if re.search(r"develop", req.text, re.IGNORECASE) else "."))
    if "tenant_isolation" in tags:
        out.append(f"Given data for two customers A and B, when customer A tries to {act}, then only A's data is returned or changed and B's data is "
                   "never exposed (B's objects answer 404).")
    if "compatibility" in tags:
        out.append("Given output produced by the previous version, when the current version produces the same data, then existing fields keep their "
                   "names and order.")
        out.append("Given a new field is added, when the output is produced, then the new field appears only after all existing fields.")
    if "performance" in tags:
        vol = f.volumes[0] if f.volumes else "the stated volume"
        dur = f.durations[0] if f.durations else "the stated time"
        out.append(f"Given {vol}, when the system must {act}, then {f.percentile or 'the run'} completes within {dur}.")
    for lo, hi in re.findall(r"\bfrom (\d+) to (\d+)\b", req.text):
        out.append(f"Given the lowest and highest possible inputs, when processed, then every value stays within {lo}-{hi} (never below {lo} or above {hi}).")
    for hours in re.findall(r"\bolder than\s+(\d+)\s+hours?\b", req.text, re.IGNORECASE):
        out.append(f"Given an item {hours} hours minus one minute old, when processed, then it is included; given {hours} hours plus one minute, then it is excluded.")
    for kind, n in f.thresholds:
        if kind == "min":
            out.append(f"Given a value of {n - 1} (just below the threshold of {n}), when processed, then the rule does not apply; given exactly {n}, then it applies.")
        else:
            out.append(f"Given exactly {n} (the limit), when processed, then it is accepted; given {n + 1}, then it is refused{' with ' + code if code else ''}.")
    if "limit" in tags and not f.thresholds and f.codes:
        out.append(f"Given usage at the limit, when the user tries to {act} once more, then the request is refused with {code or '403'} and the message names the limit.")
    if "idempotency" in tags:
        out.append("Given the action or event has already been processed once, when it happens again, then no duplicate is created and the result is unchanged.")
    if "concurrency" in tags:
        out.append("Given two processes start the same work at the same time, when both run, then exactly one executes it.")
    if "failure" in tags:
        out.append(f"Given a dependency fails or times out, when the system must {act}, then it follows the stated fallback, nothing is lost and later runs continue.")
    if "state" in tags:
        out.append("Given an item in each relevant status, when the action is taken, then the status changes only as the requirement states.")
    if "compliance" in tags:
        paths = re.findall(r"\b(pipeline|regenerate(?: with tone)?|A/B variants?|variants|tone)\b", req.text, re.IGNORECASE)
        scope = f" produced by every path ({', '.join(dict.fromkeys(p.lower() for p in paths))})" if paths else ""
        out.append(f"Given output{scope}, when it is checked, then it complies: {req.text[:140]}")
    if "security" in tags:
        out.append("Given a request with a missing, wrong or replayed signature, when it is received, then it is rejected and nothing changes.")
        if re.search(r"not configured|unset|missing secret", req.text, re.IGNORECASE):
            out.append("Given the secret is not configured, when any request arrives, then it is rejected (fail closed).")
        if re.search(r"rate[- ]limit", req.text, re.IGNORECASE):
            out.append("Given one client sends requests far above the normal rate, when the limit is reached, then further requests are refused (429).")
    if "schedule" in tags and "performance" not in tags:
        out.append(f"Given the scheduler is running, when time passes, then the work runs on the stated schedule ({req.text[:80]}).")
    if not out:
        out.append(f"Given the preconditions, when the user tries to {act}, then: {req.text[:160]}")
    return list(dict.fromkeys(out))


def defines_numbers(context: str) -> bool:
    """The document states its numbers elsewhere (a table row or a list with figures): a limit 'their plan allows' is defined there."""
    return bool(re.search(r"^\s*\|.*\d.*\|\s*$", context, re.MULTILINE))


def ambiguities_and_questions(req: Requirement, tags: list[str], f: Facts, context: str = "") -> tuple[list[str], list[str]]:
    amb, qs = [], []
    for pat, q in VAGUE.items():
        if re.search(pat, req.text, re.IGNORECASE):
            amb.append(f"vague: '{re.search(pat, req.text, re.IGNORECASE).group(0)}'")
            qs.append(q)
    if "performance" in tags and not f.durations:
        amb.append("performance target without a number")
        qs.append("What is the response-time target and the load it applies to?")
    if "performance" in tags and f.durations and not re.search(r"concurren|at once|per second|users", req.text, re.IGNORECASE):
        qs.append("At what concurrency does the performance target apply (one request, or many users at once)?")
    if "authorization" in tags and not f.codes and not re.search(r"\b(refus|reject|denied|error)\w*", req.text, re.IGNORECASE):
        qs.append("What should a refused user see (status code and message)?")
    if "limit" in tags and not f.thresholds and not re.search(r"\d", req.text) and not defines_numbers(context):
        amb.append("limit without a number")
        qs.append("What is the exact limit?")
    if "failure" not in tags and re.search(r"\b(send|fetch|call|webhook|email|export)\w*", req.text, re.IGNORECASE):
        qs.append("What should happen when this fails (retry, error shown, silent)?")
    return list(dict.fromkeys(amb)), list(dict.fromkeys(qs))


def extract(text: str, source: str) -> list[Requirement]:
    reqs = []
    for i, (label, body) in enumerate(split_items(text)[:60], 1):
        rid = label if label else f"R-{i:02d}"
        reqs.append(Requirement(id=rid, text=body[:600], source=source, kind="functional"))
    seen: dict[str, int] = {}
    for r in reqs:   # duplicate labels (two "1." lists) get a suffix
        seen[r.id] = seen.get(r.id, 0) + 1
        if seen[r.id] > 1:
            r.id = f"{r.id}-{seen[r.id]}"
    return reqs


def review(req: Requirement, context: str = "") -> None:
    """Fill kind, tags, acceptance criteria, ambiguities and questions in place (call after mapping, so criteria name endpoints)."""
    tags = tags_of(req.text)
    f = facts_of(req.text)
    req.tags = tags
    req.kind = kind_of(tags)
    crit = acceptance_criteria(req, tags, f)
    req.acceptance = list(dict.fromkeys([*crit, *req.acceptance]))[:12]
    amb, qs = ambiguities_and_questions(req, tags, f, context)
    req.ambiguities = list(dict.fromkeys([*req.ambiguities, *amb]))
    req.questions = list(dict.fromkeys([*req.questions, *qs]))
    vague_only = bool(amb) and not (f.codes or f.thresholds or f.durations or f.endpoints)
    req.testable = not vague_only


def document_questions(reqs: list[Requirement], text: str) -> list[str]:
    qs = []
    if reqs and not any("failure" in r.tags for r in reqs):
        qs.append("No requirement says what happens on errors or outages: what should users see, and is anything retried?")
    if reqs and not any(t in r.tags for r in reqs for t in ("authorization", "authentication", "tenant_isolation")):
        qs.append("Who may use this feature, and may one customer ever see another customer's data here?")
    if re.search(r"\b(email|digest|newsletter|mail)\b", text, re.IGNORECASE) and not re.search(r"\b(provider|smtp|sendgrid|ses|postmark|resend)\b", text, re.IGNORECASE):
        qs.append("How is it delivered: which email provider, sender address and unsubscribe mechanism?")
    if reqs and all(not r.testable for r in reqs):
        qs.append("No requirement here is testable as written: please add measurable acceptance criteria before testing starts.")
    return qs


# -- relevance: the semantic audit's core ----------------------------------------------------------------
WORD = re.compile(r"[A-Za-z][a-z]+|[A-Z]+(?![a-z])|\d+")
STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "be", "is", "are", "must", "may", "can", "not", "no", "only", "any", "its", "it", "their", "that", "this", "as", "by", "at", "from", "every", "each", "when", "then", "given", "than", "more", "less", "one", "two", "all", "into", "out", "per", "so", "if", "do", "does", "should", "shall", "will", "which", "who", "what", "how", "new", "existing", "request", "requests", "api", "app", "data", "get", "post", "put", "patch", "delete", "test", "tests", "backend", "frontend", "service", "services", "http", "response", "id", "ids", "py", "ts", "tsx", "src", "lib", "allowed"}
SYNONYMS = [
    {"invoice", "invoices", "bill", "billing", "payment", "payments", "subscription", "subscriptions", "razorpay", "checkout", "plan", "plans"},
    {"export", "exports", "csv", "download"},
    {"tenant", "tenants", "customer", "customers", "owner", "isolation", "scoped"},
    {"role", "roles", "admin", "operator", "operators", "permission", "permissions", "authorization", "forbidden", "403", "reviewer", "viewer"},
    {"login", "token", "authentication", "auth", "jwt", "session", "401", "deps"},
    {"seed", "seeding", "autoseed", "backfill"},
    {"monitor", "monitors", "subreddit", "subreddits"},
    {"score", "scoring", "scored", "intent", "rescore"},
    {"alert", "alerts", "notify", "notification", "notifications", "slack", "discord"},
    {"draft", "drafts", "comment", "comments", "reply", "replies", "generation", "generate", "regenerate", "variants", "variant", "tone", "ab"},
    {"disclosure", "disclose", "disclosed", "compliance", "gate", "quality", "spam", "fake", "fabricated"},
    {"approve", "approval", "approved", "review", "reject", "rejected", "pending", "bulk"},
    {"auto", "autoapprove"},
    {"schedule", "scheduled", "scheduling"},
    {"pipeline", "scheduler", "worker", "lifespan", "startup", "background", "discover", "discovery", "interval", "apscheduler"},
    {"limit", "limits", "cap", "usage", "quota", "max"},
    {"signature", "hmac", "secret", "verify", "verification"},
    {"conversion", "conversions", "track", "tracking", "funnel", "utm"},
    {"team", "teams", "member", "members"},
    {"performance", "load", "latency", "percentile", "p95", "throughput", "volume", "k6"},
    {"digest", "weekly", "email"},
]
SYN_INDEX = {w: i for i, grp in enumerate(SYNONYMS) for w in grp}


def _stem(w: str) -> str:
    """Truncation stemming: drop a plural/verb suffix, keep the first 5 letters (generated/generate, created/create, threads/thread)."""
    w = w.lower()
    for suf in ("ing", "ed", "es", "s"):
        if len(w) > 4 and w.endswith(suf):
            w = w[: -len(suf)]
            break
    return w[:5]


def concepts(text: str) -> set[str]:
    """Content words and synonym-group ids of a requirement or an identifier (`test_skips_nsfw`, `planLimits`, `/api/plans/usage`)."""
    out: set[str] = set()
    for raw in WORD.findall(text.replace("_", " ").replace("-", " ").replace("/", " ").replace(".", " ")):
        w = raw.lower()
        if w in STOP or len(w) < 3:
            continue
        g = SYN_INDEX.get(w, SYN_INDEX.get(_stem(w)))
        out.add(f"#g{g}" if g is not None else _stem(w))
    return out


Verdict = Literal["RELEVANT", "WEAK", "UNRELATED"]


def core_text(text: str) -> str:
    """The requirement without parenthetical examples: "(discover, score, notify, generate, auto-approve)" lists context, not the subject."""
    return re.sub(r"\([^)]*\)", " ", text)


def relevance(req_text: str, target: str, tags: list[str] | None = None) -> tuple[Verdict, str]:
    """Does `target` (a test case title, an existing test id, a code node id) plausibly exercise this requirement?"""
    rq, tg = concepts(core_text(req_text)), concepts(target)
    shared = rq & tg
    groups = {s for s in shared if s.startswith("#g")}
    words = shared - groups
    if len(groups) >= 2 or (groups and words) or len(words) >= 2:
        return "RELEVANT", f"shares {', '.join(sorted(_label(s) for s in shared))[:120]}"
    if len(shared) == 1:
        return "WEAK", f"only '{_label(next(iter(shared)))}' in common"
    return "UNRELATED", "nothing in common with the requirement"


def _label(c: str) -> str:
    return min(SYNONYMS[int(c[2:])]) + "…" if c.startswith("#g") else c


# -- mapping to code -------------------------------------------------------------------------------------
_INDEX: dict[str, tuple[list, dict[str, float]]] = {}


def _concept_index(store, snap):
    """Concepts (words + synonym groups) of every product symbol and endpoint, with IDF weights; cached per snapshot."""
    import math

    from intelligence.graph.model import NodeType

    if snap.id in _INDEX:
        return _INDEX[snap.id]
    docs = []
    for n in store.nodes(snap.id):
        if n.type not in (NodeType.SYMBOL, NodeType.ENDPOINT, NodeType.TABLE, NodeType.COMPONENT):
            continue
        if re.search(r"(^|/)tests?/|(^|/)test_|\.(test|spec)\.", n.path or ""):
            continue
        docs.append((n, concepts(f"{n.id} {n.name}")))
    df: dict[str, int] = {}
    for _, cs in docs:
        for c in cs:
            df[c] = df.get(c, 0) + 1
    idf = {c: math.log((len(docs) + 1) / (d + 0.5)) for c, d in df.items()}
    _INDEX.clear()
    _INDEX[snap.id] = (docs, idf)
    return docs, idf


_CLIENTS: dict[str, set[str]] = {}


def _clients(store, snap) -> set[str]:
    """Symbols that call one of the product's own endpoints over HTTP (frontend API clients)."""
    from intelligence.graph.model import EdgeType

    if snap.id not in _CLIENTS:
        _CLIENTS.clear()
        _CLIENTS[snap.id] = {e.src for e in store.edges(snap.id, type=EdgeType.CONSUMES)}
    return _CLIENTS[snap.id]


def map_to_code(req: Requirement, store, snap, retriever, k: int = 6) -> list[str]:
    """Product code a requirement is about: explicit endpoints, then concept matches (synonym-aware, IDF-weighted), then retrieval hits
    that pass `relevance()`. Existing tests are never mapped here; they are linked, and judged, in `trace()`."""
    from intelligence.graph.model import NodeType

    f = facts_of(req.text)
    eps = {n.name: n.id for n in store.nodes(snap.id, type=NodeType.ENDPOINT)}
    explicit = [eps[e] for e in f.endpoints if e in eps]
    docs, idf = _concept_index(store, snap)
    clients = _clients(store, snap)
    rq = concepts(core_text(req.text))
    scored = []
    for n, cs in docs:
        shared = cs & rq
        if not shared:
            continue
        w = sum(idf.get(c, 0) for c in shared) * (1.25 if n.type == NodeType.ENDPOINT else 0.5 if n.id in clients else 1.0)
        if len(shared) >= 2 or w >= 3.0:
            scored.append((w, n.id))
    scored.sort(reverse=True)
    top = scored[0][0] if scored else 0
    by_concept = [nid for w, nid in scored if w >= 0.6 * top][:k]
    strong = []
    for h in retriever.search(req.text, k=k * 4):
        n = h.node
        if n.type in (NodeType.FILE, NodeType.MODULE, NodeType.TEST):
            continue
        if relevance(req.text, f"{n.id} {n.name}")[0] == "RELEVANT":
            strong.append(n.id)
    return subject_first(req.text, list(dict.fromkeys([*explicit, *by_concept, *strong]))[:k])


def subject_first(text: str, nodes: list[str]) -> list[str]:
    """Order mapped nodes so the endpoint named by the requirement's subject (the words before its first modal verb, e.g.
    "Payment webhooks" in "Payment webhooks must be rejected...") comes first: test design and generation use the first endpoints."""
    m = re.split(r"\b(?:must|should|shall|can|cannot|may|will|is|are|keeps?|has|have)\b", core_text(text), maxsplit=1)
    subject = concepts(m[0]) if m else set()
    if not subject:
        return nodes
    def score(n: str) -> int:
        if not n.startswith("endpoint:"):
            return 0
        path = n.split(" ", 1)[-1]
        return len(concepts(re.sub(r"[/_{}-]+", " ", path)) & subject)
    best = max((score(n) for n in nodes), default=0)
    if best == 0:
        return nodes
    first = [n for n in nodes if score(n) == best]
    return [*first, *[n for n in nodes if n not in first]]


# -- test design -----------------------------------------------------------------------------------------
CAP_FOR_TAG = {"authorization": "authorization", "authentication": "authentication", "tenant_isolation": "tenant_isolation",
               "compatibility": "backward_compatibility", "performance": "load", "idempotency": "idempotency", "concurrency": "concurrency",
               "failure": "dependency_failure", "state": "state_transition", "security": "api_security", "compliance": "negative"}
TYPE_FOR_CAP = {"authorization": "authz", "authentication": "authz", "tenant_isolation": "tenant_isolation", "backward_compatibility": "contract",
                "load": "performance", "idempotency": "idempotency", "concurrency": "concurrency", "dependency_failure": "negative",
                "state_transition": "state_transition", "api_security": "negative", "boundary": "boundary", "negative": "negative"}


def _criterion_capability(crit: str, req: Requirement) -> str:
    c = crit.lower()
    if "just below the threshold" in c or "(the limit)" in c:
        return "boundary"
    if "without a valid login token" in c:
        return "authentication"
    if "two customers" in c:
        return "tenant_isolation"
    if "role" in c or "without permission" in c or "refused with 403" in c:
        return "authorization"
    if "previous version" in c or "new field" in c:
        return "backward_compatibility"
    if "completes within" in c:
        return "volume" if re.search(r"\b\d{4,}|[\d,]{5,}", crit) else "load"
    if "processed once" in c:
        return "idempotency"
    if "same time" in c:
        return "concurrency"
    if "fails or times out" in c:
        return "dependency_failure"
    if "relevant status" in c:
        return "state_transition"
    if "signature" in c or "secret is not configured" in c or "rate" in c:
        return "api_security"
    if "complies" in c:
        return "guardrails" if "ai" in req.tags else "negative"
    if "schedule" in c:
        return "integration"
    return "api" if any(n.startswith("endpoint:") for n in req.mapped_nodes) else "integration"


def _gwt(crit: str) -> tuple[list[str], list[str], list[str]]:
    pre, steps, exp = [], [], []
    for part in re.split(r";\s*(?=given)", crit, flags=re.IGNORECASE):
        m = re.match(r"\s*Given (.+?), when (.+?), then (.+?)\.?$", part.strip(), re.IGNORECASE)
        if m:
            pre.append(m.group(1))
            steps.append(m.group(2)[:1].upper() + m.group(2)[1:])
            exp.append(m.group(3)[:1].upper() + m.group(3)[1:])
        else:
            steps.append(part.strip())
    return pre, steps, exp or ["Behaviour matches the requirement."]


def design_cases(req: Requirement, start: int) -> list[TestCase]:
    """One case per acceptance criterion, traced to this requirement only. Boundary criteria become a below/at pair in one case."""
    cases = []
    for i, crit in enumerate(req.acceptance, start):
        cap = _criterion_capability(crit, req)
        pre, steps, exp = _gwt(crit)
        target = "k6" if cap in ("load", "volume") else ("playwright" if "ui" in req.tags and cap in ("integration", "api") else "pytest")
        title = f"{req.id}: {pre[0][:70]} → {exp[0][:70]}" if pre and exp else f"{req.id}: {crit[:120]}"
        cases.append(TestCase(id=f"TC-{i:03d}", title=title, capability_id=cap, type=TYPE_FOR_CAP.get(cap, "positive"),
                              priority="P0" if cap in ("authorization", "authentication", "tenant_isolation", "api_security", "guardrails") else "P1",
                              preconditions=pre, steps=steps, expected=exp, trace=Trace(node_ids=list(req.mapped_nodes), requirement_ids=[req.id]),
                              automation_candidate=True, automation_target=target, generated_by="template"))
    return cases


# -- traceability and semantic audit ---------------------------------------------------------------------
DISTINCTIVE_IDF = 3.69   # log(1 / 2.5%): a concept used by fewer than 2.5% of the product's symbols


def _distinctive(req_text: str, target: str, idf: dict[str, float] | None) -> bool:
    """An existing test counts only when it shares a concept that is rare in this codebase, not just `user` or `settings`."""
    if not idf:
        return True
    shared = concepts(core_text(req_text)) & concepts(target)
    return any(idf.get(c, DISTINCTIVE_IDF + 1) >= DISTINCTIVE_IDF for c in shared)


def trace(reqs: list[Requirement], cases: list[TestCase], regression_tests: list[str], model_rejects: dict[str, set[str]] | None = None,
          idf: dict[str, float] | None = None) -> tuple[list[RequirementTrace], list[str]]:
    """Judge every requirement link and prune unrelated ones from the cases. Returns (traces, findings)."""
    model_rejects = model_rejects or {}
    out: list[RequirementTrace] = []
    findings: list[str] = []
    for r in reqs:
        links: list[TraceLink] = []
        rejected = model_rejects.get(r.id, set())
        for c in cases:
            if r.id not in c.trace.requirement_ids:
                continue
            derived = c.generated_by in ("template", "domain") and c.title.startswith(f"{r.id}:")
            verdict, why = ("RELEVANT", "derived from this requirement by the completeness review" if c.generated_by == "domain"
                            else "designed from this requirement's acceptance criteria") if derived else relevance(
                r.text, f"{c.title} {' '.join(c.steps)} {c.capability_id}")
            judged = "rules"
            if c.id in rejected and verdict != "UNRELATED":
                verdict, why, judged = "UNRELATED", "the model judged this case unrelated", "model"
            if verdict == "UNRELATED":
                c.trace.requirement_ids = [x for x in c.trace.requirement_ids if x != r.id]
                findings.append(f"{r.id}: removed unrelated case {c.id} ({c.title[:60]})")
            links.append(TraceLink(target=c.id, kind="case", verdict=verdict, reason=why, judged_by=judged))
        for t in regression_tests:
            verdict, why = relevance(r.text, t)
            if verdict == "RELEVANT" and not _distinctive(r.text, t, idf):
                verdict, why = "WEAK", "shares only common words with the requirement"
            if t in rejected and verdict != "UNRELATED":
                verdict, why = "UNRELATED", "the model judged this test unrelated"
            if verdict != "UNRELATED":
                links.append(TraceLink(target=t, kind="test", verdict=verdict, reason=why))
        kept = []
        for n in r.mapped_nodes:
            verdict, why = relevance(r.text, n)
            if n in rejected:
                verdict, why = "UNRELATED", "the model judged this code unrelated"
            if n.startswith("test:") and verdict != "RELEVANT":
                findings.append(f"{r.id}: dropped mapping to {n} ({why})")
                continue
            kept.append(n)
            links.append(TraceLink(target=n, kind="code", verdict=verdict, reason=why))
        dropped = set(r.mapped_nodes) - set(kept)
        r.mapped_nodes = kept
        for c in cases:
            if r.id in c.trace.requirement_ids and dropped:
                c.trace.node_ids = [n for n in c.trace.node_ids if n not in dropped]
        relevant_cases = [lk for lk in links if lk.kind == "case" and lk.verdict == "RELEVANT"]
        if not r.testable:
            status, note = "UNTESTABLE", "needs measurable acceptance criteria first"
        elif relevant_cases:
            status, note = "COVERED", f"{len(relevant_cases)} relevant test case(s)"
        elif any(lk.kind in ("case", "test") and lk.verdict == "WEAK" for lk in links):
            status, note = "PARTIAL", "only weakly related tests"
        else:
            status, note = "NOT_COVERED", "no relevant test"
        if not any(lk.kind == "code" for lk in links):
            note += "; no code found for it in the repository"
        out.append(RequirementTrace(requirement_id=r.id, status=status, links=links, note=note))
    return out, findings
