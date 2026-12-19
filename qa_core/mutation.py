"""Mutation testing: does the test suite notice when the code behind a requirement is subtly wrong?

Mutants are small, plausible defects made in the functions the requirements map to (flip a comparison, swap and/or, negate a check,
shift a limit by one, invert a returned boolean, drop a raise inside a check). A sandbox job first runs the tests on the unchanged
code and keeps only those that pass; then, for each mutant, applies it, runs those tests and restores the file. A mutant is KILLED when a
test fails, SURVIVED when every test still passes (the tests miss that defect), TIMEOUT when the run hangs. The mutation score per
requirement says how well its tests protect it. Python only for now.
"""

from __future__ import annotations

import ast
import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FLIP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.In: ast.NotIn, ast.NotIn: ast.In,
        ast.Is: ast.IsNot, ast.IsNot: ast.Is}
SYM = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=", ast.Eq: "==", ast.NotEq: "!=", ast.In: "in", ast.NotIn: "not in", ast.Is: "is", ast.IsNot: "is not"}


SQL_WHERE = re.compile(r"\bWHERE\s+(.+?)(?=\s+(?:ORDER|GROUP|LIMIT|HAVING)\b|;|$)", re.IGNORECASE | re.DOTALL)


def _widen(sql: str) -> str:
    """`WHERE a = ? AND b = ?` → `WHERE (1=1 OR a = ? AND b = ?)`: the filter no longer filters, the parameters still line up."""
    return SQL_WHERE.sub(lambda m: f"WHERE (1=1 OR {m.group(1).strip()})", sql, count=1)


@dataclass
class Mutant:
    id: str
    path: str
    line: int
    symbol: str
    operator: str
    description: str
    requirement_ids: list[str] = field(default_factory=list)
    content: str = ""


def _function_nodes(tree: ast.AST, names: set[str]) -> list[ast.AST]:
    return [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name in names]


def _sites(fn: ast.AST) -> list[tuple[str, ast.AST, Any]]:
    """Mutation sites inside one function: (operator, node, detail)."""
    out = []
    for n in ast.walk(fn):
        if isinstance(n, ast.Compare):
            for i, op in enumerate(n.ops):
                if type(op) in FLIP:
                    out.append(("flip comparison", n, i))
            for i, c in enumerate(n.comparators):
                if isinstance(c, ast.Constant) and isinstance(c.value, int) and not isinstance(c.value, bool):
                    out.append(("off by one", n, i))
        elif isinstance(n, ast.BoolOp):
            out.append(("swap and/or", n, None))
        elif isinstance(n, ast.If):
            out.append(("negate condition", n, None))
            if any(isinstance(s, ast.Raise) for s in n.body):
                out.append(("remove check", n, None))
        elif isinstance(n, ast.Return) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, bool):
            out.append(("invert return", n, None))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and SQL_WHERE.search(n.value):
            out.append(("widen SQL filter", n, "sql"))
    # limits are often literals outside the comparison (`limit = 3 if plan == "free" else 50`): shift any int literal ≥ 2 by one
    seen = {id(c) for _, node, d in out if _ == "off by one" for c in [node.comparators[d]]}
    for n in ast.walk(fn):
        if isinstance(n, ast.Constant) and isinstance(n.value, int) and not isinstance(n.value, bool) and n.value >= 2 and id(n) not in seen:
            out.append(("off by one", n, "const"))
    return out


def _apply(tree: ast.Module, target: ast.AST, op: str, detail: Any) -> str:
    """Mutate the node in a copy of the module that sits where `target` sits, and return the new source."""
    path: list[tuple[str, int | None]] = []

    def find(node: ast.AST, trail: list) -> bool:
        if node is target:
            path.extend(trail)
            return True
        for name, value in ast.iter_fields(node):
            if isinstance(value, list):
                for i, item in enumerate(value):
                    if isinstance(item, ast.AST) and find(item, [*trail, (name, i)]):
                        return True
            elif isinstance(value, ast.AST) and find(value, [*trail, (name, None)]):
                return True
        return False

    find(tree, [])
    mod = copy.deepcopy(tree)
    node: Any = mod
    parent: Any = None
    for name, i in path:
        parent = node
        node = getattr(node, name) if i is None else getattr(node, name)[i]
    if (op == "off by one" and detail == "const") or op == "widen SQL filter":
        name, i = path[-1]
        new = ast.Constant(value=node.value + 1) if op == "off by one" else ast.Constant(value=_widen(node.value))
        if i is None:
            setattr(parent, name, new)
        else:
            getattr(parent, name)[i] = new
        return ast.unparse(ast.fix_missing_locations(mod))
    if op == "flip comparison":
        node.ops[detail] = FLIP[type(node.ops[detail])]()
    elif op == "off by one":
        c = node.comparators[detail]
        node.comparators[detail] = ast.Constant(value=c.value + 1)
    elif op == "swap and/or":
        node.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
    elif op == "negate condition":
        node.test = ast.UnaryOp(op=ast.Not(), operand=node.test)
    elif op == "remove check":
        node.body = [ast.Pass() if isinstance(s, ast.Raise) else s for s in node.body]
    elif op == "invert return":
        node.value = ast.Constant(value=not node.value.value)
    return ast.unparse(ast.fix_missing_locations(mod))


def _describe(op: str, node: Any, detail: Any) -> str:
    if op == "flip comparison":
        a = type(node.ops[detail])
        return f"`{SYM[a]}` → `{SYM[FLIP[a]]}`"
    if op == "off by one" and detail == "const":
        return f"literal {node.value} → {node.value + 1}"
    if op == "widen SQL filter":
        m = SQL_WHERE.search(node.value)
        return f"SQL `WHERE {m.group(1).strip()[:50]}` matches every row"
    if op == "off by one":
        v = node.comparators[detail].value
        return f"limit {v} → {v + 1}"
    if op == "swap and/or":
        return "`and` → `or`" if isinstance(node.op, ast.And) else "`or` → `and`"
    if op == "negate condition":
        return f"`if {ast.unparse(node.test)[:60]}` → `if not (...)`"
    if op == "remove check":
        return f"the raise under `if {ast.unparse(node.test)[:60]}` is removed"
    return f"`return {node.value.value}` → `return {not node.value.value}`"


def make_mutants(repo_root: Path, targets: dict[str, dict[str, list[str]]], per_function: int = 6, limit: int = 40) -> list[Mutant]:
    """`targets`: repo-relative file → {function name → requirement ids}. At most `per_function` mutants per function, `limit` in all,
    spread across operators so one function full of comparisons doesn't crowd out the others."""
    out: list[Mutant] = []
    for rel, fns in sorted(targets.items()):
        f = repo_root / rel
        if not f.exists() or f.suffix != ".py":
            continue
        try:
            tree = ast.parse(f.read_text())
        except SyntaxError:
            continue
        for fn in _function_nodes(tree, set(fns)):
            sites = _sites(fn)
            by_op: dict[str, list] = {}
            for s in sites:
                by_op.setdefault(s[0], []).append(s)
            picked, k = [], 0
            while len(picked) < per_function and any(by_op.values()):
                for op in list(by_op):
                    if by_op[op] and len(picked) < per_function:
                        picked.append(by_op[op].pop(0))
                k += 1
            for op, node, detail in picked:
                try:
                    content = _apply(tree, node, op, detail)
                except Exception:  # noqa: BLE001, S112 -- a site that can't be mutated cleanly is skipped, not an error
                    continue
                out.append(Mutant(id=f"m{len(out) + 1:03d}", path=rel, line=getattr(node, "lineno", 0), symbol=fn.name, operator=op,
                                  description=_describe(op, node, detail), requirement_ids=list(fns[fn.name]), content=content))
                if len(out) >= limit:
                    return out
    return out


HARNESS = r'''
import json, os, shutil, subprocess, sys, time
W = os.environ.get("QA_WORK", "/work")
spec = json.load(open(W + "/mutants.json"))
tests, timeout = spec["tests"], int(spec.get("timeout", 60))
last = {"output": ""}
def run(ids, stop_early=True, limit=None):
    t0 = time.time()
    if os.path.exists(W + "/r.json"):
        os.remove(W + "/r.json")
    try:
        p = subprocess.run([sys.executable, "-m", "pytest", "-q", *(["-x"] if stop_early else []), "-p", "no:cacheprovider",
                            "--json-report", "--json-report-file=" + W + "/r.json", *ids],
                           capture_output=True, text=True, timeout=limit or timeout)
    except subprocess.TimeoutExpired:
        return "timeout", [], time.time() - t0
    last["output"] = (p.stdout + p.stderr)[-1500:]
    try:
        rep = json.load(open(W + "/r.json"))
    except Exception:
        return "error", [], time.time() - t0
    return p.returncode, rep.get("tests", []), time.time() - t0
# baseline: every test, no early stop, a budget for the whole suite; only tests that pass here judge the mutants
code, base, secs = run(tests, stop_early=False, limit=max(timeout * 5, 300))
passing = [t["nodeid"] for t in base if t.get("outcome") == "passed"]
# each mutant run gets a budget based on how long the passing tests took unmutated
timeout = max(timeout, int(secs * 3) + 30)
out = {"baseline_passing": passing, "baseline_total": len(base), "mutants": []}
if not passing:
    out["baseline_problem"] = ("the unmutated tests timed out" if code == "timeout" else
                               "no test passed before any mutation" if base else "the tests did not run: " + last["output"])
for m in spec["mutants"]:
    original = open(m["path"]).read()
    open(m["path"], "w").write(m["content"])
    try:
        if not passing:
            out["mutants"].append({"id": m["id"], "outcome": "NOT_RUN", "killed_by": []}); continue
        code, res, secs = run(passing)
        failed = [t["nodeid"] for t in res if t.get("outcome") in ("failed", "error")]
        outcome = "TIMEOUT" if code == "timeout" else ("KILLED" if failed or code not in (0, "error") else ("ERROR" if code == "error" else "SURVIVED"))
        out["mutants"].append({"id": m["id"], "outcome": outcome, "killed_by": failed[:5], "seconds": round(secs, 2)})
    finally:
        open(m["path"], "w").write(original)
json.dump(out, open(W + "/mutation-report.json", "w"), indent=1)
'''


def score(mutants: list[Mutant], outcomes: dict[str, dict]) -> dict[str, Any]:
    """Overall and per-requirement mutation scores: killed (incl. timeouts) ÷ mutants that ran."""
    ran = [m for m in mutants if outcomes.get(m.id, {}).get("outcome") in ("KILLED", "SURVIVED", "TIMEOUT")]
    killed = [m for m in ran if outcomes[m.id]["outcome"] in ("KILLED", "TIMEOUT")]
    by_req: dict[str, dict[str, Any]] = {}
    for m in ran:
        for rid in m.requirement_ids or ["(unmapped)"]:
            b = by_req.setdefault(rid, {"mutants": 0, "killed": 0, "survived": []})
            b["mutants"] += 1
            if m in killed:
                b["killed"] += 1
            else:
                b["survived"].append(f"{m.path}:{m.line} {m.symbol}: {m.description}")
    for b in by_req.values():
        b["score"] = round(b["killed"] / b["mutants"], 3) if b["mutants"] else None
    return {"mutants": len(mutants), "ran": len(ran), "killed": len(killed), "survived": len(ran) - len(killed),
            "score": round(len(killed) / len(ran), 3) if ran else None, "by_requirement": by_req}


def spec_json(mutants: list[Mutant], tests: list[str], timeout: int = 60) -> str:
    return json.dumps({"tests": tests, "timeout": timeout, "mutants": [{"id": m.id, "path": m.path, "content": m.content} for m in mutants]})
