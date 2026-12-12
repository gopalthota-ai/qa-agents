"""Bounded repair loop guardrails: the diff checker rejects any repair that weakens a test (plan §13)."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

WEAKER_PY = [(re.compile(r"\bpytest\.(skip|xfail)\b"), "adds skip/xfail"), (re.compile(r"@pytest\.mark\.(skip|skipif|xfail)"), "adds skip/xfail marker"),
             (re.compile(r"except\s*(Exception|BaseException)?\s*:\s*\n\s*(pass|return|\.\.\.)"), "swallows exceptions"),
             (re.compile(r"assert\s+True\b"), "trivial assertion"), (re.compile(r"assert\s+r(esponse)?\.status_code\s*!=\s*500\s*$", re.MULTILINE), "status != 500 as only check")]
WEAKER_TS = [(re.compile(r"\b(it|test|describe)\.(skip|only|todo|fixme)\s*\("), "adds skip/only/todo/fixme"), (re.compile(r"expect\(true\)\.toBe\(true\)"), "trivial assertion"),
             (re.compile(r"catch\s*(\([^)]*\))?\s*\{\s*\}"), "swallows exceptions")]
TIMEOUT_PY = re.compile(r"timeout\s*=\s*(\d+(?:\.\d+)?)")
TIMEOUT_TS = re.compile(r"(?:timeout|setTimeout|waitForTimeout)\s*[:(]\s*(\d+)")
STATUS_SET = re.compile(r"status_code\s+in\s*\(([^)]*)\)")


@dataclass
class RepairCheck:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    before_assertions: int = 0
    after_assertions: int = 0


def _py_asserts(src: str) -> tuple[int, dict[str, int]]:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return -1, {}
    per_test: dict[str, int] = {}
    total = 0
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            n = sum(isinstance(x, ast.Assert) for x in ast.walk(node))
            per_test[node.name] = n
            total += n
    return total, per_test


def _ts_asserts(src: str) -> int:
    return len(re.findall(r"\bexpect\s*\(", src))


def check_repair(path: str, before: str, after: str) -> RepairCheck:
    """A repair may fix setup, selectors, imports and data; it may not remove or weaken assertions, widen timeouts or skip."""
    reasons: list[str] = []
    is_py = path.endswith(".py")
    if is_py:
        b_total, b_per = _py_asserts(before)
        a_total, a_per = _py_asserts(after)
        if a_total < 0:
            return RepairCheck(False, ["repaired file does not parse"], max(b_total, 0), 0)
        for name, n in b_per.items():
            if name.startswith("test") and name not in a_per:
                reasons.append(f"test {name} removed")
            elif name.startswith("test") and a_per[name] < n:
                reasons.append(f"{name}: assertions {n} -> {a_per[name]}")
        if a_total < b_total:
            reasons.append(f"total assertions {b_total} -> {a_total}")
        for rx, why in WEAKER_PY:
            if len(rx.findall(after)) > len(rx.findall(before)):
                reasons.append(why)
        for m_b, m_a in zip(STATUS_SET.findall(before), STATUS_SET.findall(after), strict=False):
            if len([x for x in m_a.split(",") if x.strip()]) > len([x for x in m_b.split(",") if x.strip()]):
                reasons.append(f"accepted status set widened: ({m_b.strip()}) -> ({m_a.strip()})")
        if STATUS_SET.search(after) and ("5" in "".join(re.findall(r"\b5\d\d\b", " ".join(STATUS_SET.findall(after)))) and not re.findall(r"\b5\d\d\b", " ".join(STATUS_SET.findall(before)))):
            reasons.append("5xx added to accepted statuses")
        b_to = [float(x) for x in TIMEOUT_PY.findall(before)]
        a_to = [float(x) for x in TIMEOUT_PY.findall(after)]
        if a_to and (max(a_to) > (max(b_to) if b_to else 0) * 1.5 + 0.5):
            reasons.append(f"timeout widened {max(b_to) if b_to else 0} -> {max(a_to)}")
        before_n, after_n = b_total, a_total
    else:
        before_n, after_n = _ts_asserts(before), _ts_asserts(after)
        if after_n < before_n:
            reasons.append(f"assertions {before_n} -> {after_n}")
        for rx, why in WEAKER_TS:
            if len(rx.findall(after)) > len(rx.findall(before)):
                reasons.append(why)
        b_to = [int(x) for x in TIMEOUT_TS.findall(before)]
        a_to = [int(x) for x in TIMEOUT_TS.findall(after)]
        if a_to and (max(a_to) > (max(b_to) if b_to else 0) * 1.5 + 500):
            reasons.append(f"timeout widened {max(b_to) if b_to else 0} -> {max(a_to)}")
        # weakened matchers: toBe/toEqual -> toBeTruthy/toBeDefined
        strong_b = len(re.findall(r"\.(toBe|toEqual|toStrictEqual|toHaveText|toContain|toMatch)\(", before))
        strong_a = len(re.findall(r"\.(toBe|toEqual|toStrictEqual|toHaveText|toContain|toMatch)\(", after))
        weak_a = len(re.findall(r"\.(toBeTruthy|toBeDefined|not\.toBeNull)\(", after))
        weak_b = len(re.findall(r"\.(toBeTruthy|toBeDefined|not\.toBeNull)\(", before))
        if strong_a < strong_b and weak_a > weak_b:
            reasons.append("strong matcher replaced by weak matcher")
    if "qa-trace" in before and "qa-trace" not in after:
        reasons.append("qa-trace header removed")
    return RepairCheck(not reasons, reasons, before_n, after_n)
