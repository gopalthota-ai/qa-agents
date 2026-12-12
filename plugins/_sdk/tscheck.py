"""Syntax validation for generated TypeScript/JavaScript via tree-sitter (no node toolchain needed on the host)."""
from __future__ import annotations

import re


def ts_syntax_errors(source: str, lang: str = "typescript") -> list[str]:
    try:
        import tree_sitter_language_pack as tslp
        from tree_sitter import Parser
    except ImportError:  # analyzers extra not installed: fall back to brace balance
        return [] if source.count("{") == source.count("}") and source.count("(") == source.count(")") else ["unbalanced brackets"]
    parser = Parser(tslp.get_language(lang))
    tree = parser.parse(source.encode())
    errs: list[str] = []

    def walk(n) -> None:
        if n.type == "ERROR" or n.is_missing:
            errs.append(f"line {n.start_point[0] + 1}: {'missing ' + n.type if n.is_missing else 'syntax error'}")
        for c in n.children:
            if len(errs) < 10:
                walk(c)

    walk(tree.root_node)
    return errs


def assertion_count(source: str) -> int:
    return len(re.findall(r"\bexpect\s*\(", source)) + len(re.findall(r"\bassert\.\w+\s*\(", source))


def has_skip_or_only(source: str) -> bool:
    return re.search(r"\b(it|test|describe)\.(skip|only|todo)\s*\(", source) is not None or "test.fixme(" in source
