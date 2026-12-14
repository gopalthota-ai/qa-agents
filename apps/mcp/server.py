"""MCP server: qa-agents as tools for MCP clients (Claude Code, Claude Desktop, IDEs). Runs locally over stdio against a workspace
(`QA_WORKSPACE`, default .qa) and exposes planning and governance, not execution: executing tests stays a deliberate CLI/API action.

    claude mcp add qa-agents -- uv run --directory /path/to/qa-agents python -m apps.mcp.server"""
from __future__ import annotations

import os
from pathlib import Path

try:  # MCP Python SDK 2.x
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # 1.x
    from mcp.server.fastmcp import FastMCP as _Server

from intelligence.service import IntelligenceService

mcp = _Server("qa-agents")


def _svc() -> IntelligenceService:
    return IntelligenceService(Path(os.environ.get("QA_WORKSPACE", ".qa")))


@mcp.tool()
def list_products() -> list[dict]:
    """Products registered in the workspace with their latest snapshot."""
    svc = _svc()
    out = []
    for pid in sorted(svc.products()):
        snap = svc.latest(pid)
        out.append({"id": pid, "snapshot": snap.id if snap else None, "sha": snap.sha if snap else None})
    return out


@mcp.tool()
def analyze_change(product: str, base: str = "HEAD~1", head: str | None = "HEAD", title: str = "") -> dict:
    """What could break, which customers are affected and what must be validated for a commit range (uses the configured models
    when reachable, otherwise deterministic tiers only)."""
    from qa_core.model_gateway import gateway_if_reachable
    from qa_core.orchestration import run_change_workflow, write_package

    svc = _svc()
    pkg = run_change_workflow(svc, product, base, head, profile="quick", gateway=gateway_if_reachable(), title=title)
    md, _ = write_package(pkg, svc.workspace / "products" / product / "packages")
    mandatory = [d.capability_id for d in pkg.applicability.decisions if d.classification.value == "MANDATORY"]
    return {"package": pkg.run_id, "risk": f"{pkg.risk.level} ({pkg.risk.score})", "impacted_endpoints": pkg.impact_summary.get("endpoints", [])[:20],
            "mandatory_capabilities": mandatory, "test_cases": len(pkg.test_cases), "regression_selected": pkg.regression.selected[:40],
            "report": str(md)}


@mcp.tool()
def assess_release(product: str, candidate: str = "HEAD", since: str | None = None, packs: list[str] | None = None) -> dict:
    """Release decision (RELEASE / HOLD / BLOCKED) for a candidate build from stored evidence, with the reasons."""
    from qa_core.governance import assess_release as _assess
    from qa_core.governance import write_release

    svc = _svc()
    rec = _assess(svc, product, candidate, since, packs=packs)
    md, _ = write_release(rec, svc.workspace)
    return {"release": rec.id, "decision": rec.decision, "required_actions": rec.required_actions,
            "gates": {g.gate_id: g.state.value for g in rec.gates if g.state.value != "NOT_APPLICABLE"}, "report": str(md)}


@mcp.tool()
def list_defects(product: str, status: str | None = None) -> list[dict]:
    """Defects in the ledger for a product (optionally one lifecycle status)."""
    from execution.defect_store import DefectStore

    return [{"id": d.id, "severity": d.severity, "status": d.status, "title": d.title, "tests": d.test_ids[:5]}
            for d in DefectStore(_svc().workspace).list(product, {status} if status else None)]


@mcp.tool()
def capability(capability_id: str) -> dict:
    """Look up a capability of the Quality Capability Registry (165 capabilities across nine domains)."""
    from qa_core.registry import load_registry

    c = next((c for c in load_registry().capabilities if c.id == capability_id), None)
    return c.model_dump(mode="json") if c else {"error": f"unknown capability {capability_id}"}


if __name__ == "__main__":
    mcp.run()
