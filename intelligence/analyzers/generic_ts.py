"""Tier 2: any tree-sitter grammar. Symbols and raw imports by node-type heuristics; no reference resolution."""
from __future__ import annotations

import re
from pathlib import Path

from intelligence.graph.model import Edge, EdgeType, Node, NodeType

from .base import FileAnalysis, Ref

DEF_TYPES = re.compile(r"^(function_(declaration|definition|item)|method_(declaration|definition)|func_literal|"
                       r"class_(declaration|definition|specifier)|struct_(item|specifier|declaration)|impl_item|trait_item|"
                       r"interface_declaration|enum_(item|declaration)|module|record_declaration|constructor_declaration|"
                       r"function_signature_item|method|singleton_method|subroutine_declaration|type_declaration)$")
IMPORT_TYPES = {"import_declaration", "import_statement", "use_declaration", "import_spec", "preproc_include", "import_header",
                "require_call", "using_directive", "package_clause", "import_directive"}
CALL_TYPES = {"call_expression", "call", "method_invocation", "invocation_expression", "function_call", "macro_invocation",
              "method_call_expression", "call_suffix"}
TEST_FILE = re.compile(r"(_test\.go|Test\w*\.java|Tests?\.cs|_spec\.rb|_test\.rb|_test\.rs|test_\w+\.\w+|\w+_test\.\w+|/tests?/)$|/tests?/")


def analyze(root: Path, rel: str, source: bytes, lang: str) -> FileAnalysis:
    fa = FileAnalysis(path=rel, lang=lang, tier=2, lines=source.count(b"\n") + 1, module_id=f"module:{Path(rel).with_suffix('').as_posix()}")
    fa.is_test_file = bool(TEST_FILE.search(rel))
    fa.nodes.append(Node(id=f"file:{rel}", type=NodeType.FILE, name=rel, path=rel, lang=lang, tier=2,
                         attrs={"lines": fa.lines, "test_file": fa.is_test_file}))
    try:
        import tree_sitter
        import tree_sitter_language_pack as tslp

        parser = tree_sitter.Parser(tslp.get_language(lang))
        tree = parser.parse(source)
    except Exception as e:  # noqa: BLE001
        fa.tier = 3
        fa.parse_errors.append(f"{rel}: no grammar for {lang} ({type(e).__name__})")
        return fa
    fa.nodes.append(Node(id=fa.module_id, type=NodeType.MODULE, name=fa.module_id.split(":", 1)[1], path=rel, lang=lang, tier=2))
    fa.edges.append(Edge(src=f"file:{rel}", dst=fa.module_id, type=EdgeType.CONTAINS, path=rel))
    if tree.root_node.has_error:
        fa.parse_errors.append(f"{rel}: syntax errors (partial analysis)")

    def text(n) -> str:
        return source[n.start_byte:n.end_byte].decode("utf-8", "replace")

    stack = [(tree.root_node, fa.module_id)]
    while stack:
        n, owner = stack.pop()
        new_owner = owner
        if DEF_TYPES.match(n.type):
            nm = n.child_by_field_name("name") or next((c for c in n.children if c.type in ("identifier", "type_identifier", "field_identifier",
                                                                                            "name", "constant")), None)
            name = text(nm) if nm is not None else f"<{n.type}@{n.start_point[0] + 1}>"
            is_test = fa.is_test_file and re.match(r"^(test|Test|it_|should_)", name) is not None
            if is_test:
                sid = f"test:{rel}::{name}"
                fa.nodes.append(Node(id=sid, type=NodeType.TEST, name=name, path=rel, span=(n.start_point[0] + 1, n.end_point[0] + 1),
                                     lang=lang, tier=2, attrs={"framework": lang}))
            else:
                sid = f"symbol:{rel}:{name}"
                fa.nodes.append(Node(id=sid, type=NodeType.SYMBOL, name=name, path=rel, span=(n.start_point[0] + 1, n.end_point[0] + 1),
                                     lang=lang, tier=2, attrs={"kind": n.type}))
            fa.edges.append(Edge(src=owner, dst=sid, type=EdgeType.CONTAINS, path=rel))
            new_owner = sid
        elif n.type in IMPORT_TYPES:
            fa.refs.append(Ref(src=fa.module_id, parts=[text(n)[:120]], kind="raw_import", line=n.start_point[0] + 1))
        elif n.type in CALL_TYPES:
            fa.refs.append(Ref(src=owner, parts=[text(n).split("(")[0][:80]], kind="unresolved_call", line=n.start_point[0] + 1))
        stack.extend((c, new_owner) for c in n.children)
    return fa
