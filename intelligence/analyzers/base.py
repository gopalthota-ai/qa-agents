"""Analyzer contracts and dispatch. Every analyzer returns a FileAnalysis; cross-file resolution happens later."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from intelligence.graph.model import Edge, Node

ANALYZER_VERSION = "0.2.5"

TIER1_LANGS = {"python", "typescript", "tsx", "javascript", "sql"}
EXT_LANG = {
    ".py": "python", ".pyi": "python", ".ts": "typescript", ".tsx": "tsx", ".js": "javascript", ".jsx": "javascript",
    ".mjs": "javascript", ".cjs": "javascript", ".sql": "sql",
    ".go": "go", ".java": "java", ".kt": "kotlin", ".rs": "rust", ".rb": "ruby", ".php": "php", ".cs": "c_sharp",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".scala": "scala", ".swift": "swift", ".dart": "dart",
    ".yaml": "yaml", ".yml": "yaml", ".json": "json", ".toml": "toml", ".ini": "ini", ".env": "dotenv", ".md": "markdown",
    ".tf": "hcl", ".sh": "bash", ".dockerfile": "dockerfile",
}
TEXT_LANGS = {"yaml", "json", "toml", "ini", "dotenv", "markdown", "hcl", "bash", "dockerfile", "text"}


@dataclass
class Ref:
    """An unresolved reference emitted by a Tier 1 analyzer: `src` refers to dotted `parts`."""

    src: str
    parts: list[str]
    kind: str  # call | method | import | fixture | type
    line: int = 0


@dataclass
class HttpRef:
    """A client-side HTTP call: resolved against ENDPOINT nodes across files."""

    src: str
    method: str
    path_pattern: str  # with `{}` placeholders
    line: int = 0


@dataclass
class FileAnalysis:
    path: str
    lang: str
    tier: int
    lines: int = 0
    nodes: list[Node] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    refs: list[Ref] = field(default_factory=list)
    http_refs: list[HttpRef] = field(default_factory=list)
    imports: dict[str, str] = field(default_factory=dict)   # local name -> dotted target (python) / module path (ts)
    module_id: str | None = None
    exports: dict[str, str] = field(default_factory=dict)   # exported name -> node id
    parse_errors: list[str] = field(default_factory=list)
    dynamic: list[str] = field(default_factory=list)        # dynamic dispatch sites: "line: description"
    is_test_file: bool = False
    mounts: list[list] = field(default_factory=list)       # [owner, target, prefix, replace]: include_router/register_blueprint


def detect(path: Path) -> str:
    name = path.name.lower()
    if name == "dockerfile" or name.endswith(".dockerfile"):
        return "dockerfile"
    return EXT_LANG.get(path.suffix.lower(), "text")


def analyze_file(root: Path, rel: str) -> FileAnalysis:
    from . import generic_ts, python_analyzer, sql_analyzer, text, ts_analyzer

    lang = detect(root / rel)
    try:
        source = (root / rel).read_bytes()
    except OSError as e:
        fa = FileAnalysis(path=rel, lang=lang, tier=3)
        fa.parse_errors.append(str(e))
        return fa
    if lang == "python":
        return python_analyzer.analyze(root, rel, source)
    if lang in ("typescript", "tsx", "javascript"):
        return ts_analyzer.analyze(root, rel, source, lang)
    if lang == "sql":
        return sql_analyzer.analyze(root, rel, source)
    if lang in TEXT_LANGS:
        return text.analyze(root, rel, source, lang)
    return generic_ts.analyze(root, rel, source, lang)
