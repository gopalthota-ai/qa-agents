"""Tier 3: text and configuration files. Only file/config nodes; applicability relies on paths and docs."""
from __future__ import annotations

from pathlib import Path

from intelligence.graph.model import Edge, EdgeType, Node, NodeType

from .base import FileAnalysis

INFRA_HINTS = ("dockerfile", "docker-compose", "k8s", "kubernetes", "helm", "terraform", ".tf", "deploy", "ansible",
               "nginx", "ingress", "serverless", "cloudformation", "pulumi")
CI_HINTS = (".github/workflows", ".gitlab-ci", "jenkinsfile", "circleci", "azure-pipelines", "bitbucket-pipelines")


def analyze(root: Path, rel: str, source: bytes, lang: str) -> FileAnalysis:
    text = source.decode("utf-8", "replace")
    fa = FileAnalysis(path=rel, lang=lang, tier=3, lines=text.count("\n") + 1)
    low = rel.lower()
    attrs = {"lines": fa.lines, "infra": any(h in low for h in INFRA_HINTS), "ci": any(h in low for h in CI_HINTS),
             "doc": lang == "markdown"}
    fa.nodes.append(Node(id=f"file:{rel}", type=NodeType.FILE, name=rel, path=rel, lang=lang, tier=3, attrs=attrs))
    if lang in ("yaml", "json", "toml", "ini", "dotenv", "hcl", "dockerfile"):
        cid = f"config:{rel}"
        fa.nodes.append(Node(id=cid, type=NodeType.CONFIG, name=Path(rel).name, path=rel, lang=lang, tier=3,
                             attrs={"infra": attrs["infra"], "ci": attrs["ci"]}))
        fa.edges.append(Edge(src=f"file:{rel}", dst=cid, type=EdgeType.CONTAINS, path=rel))
    return fa
