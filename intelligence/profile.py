"""Product profile: what the platform believes about a product, with human corrections that always win."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field

from qa_core.schemas.common import QAModel, now

from .graph.model import NodeType, Snapshot
from .graph.store import GraphStore

FRAMEWORK_HINTS = {
    "fastapi": "FastAPI", "flask": "Flask", "django": "Django", "starlette": "Starlette", "express": "Express", "fastify": "Fastify",
    "next": "Next.js", "react": "React", "vue": "Vue", "angular": "Angular", "sqlalchemy": "SQLAlchemy", "prisma": "Prisma",
    "celery": "Celery", "redis": "Redis", "kafka-python": "Kafka", "boto3": "AWS SDK", "stripe": "Stripe", "pytest": "pytest",
    "vitest": "Vitest", "jest": "Jest", "@playwright/test": "Playwright", "playwright": "Playwright", "cypress": "Cypress",
}


class Correction(QAModel):
    key: str
    value: Any
    by: str = "human"
    reason: str = ""
    at: str = Field(default_factory=lambda: now().isoformat())


class ProductProfile(QAModel):
    product_id: str
    name: str
    repo_root: str
    branch: str
    languages: dict[str, int] = Field(default_factory=dict)       # lang -> files
    tiers: dict[str, int] = Field(default_factory=dict)           # "1"|"2"|"3" -> files
    frameworks: list[str] = Field(default_factory=list)
    test_frameworks: list[str] = Field(default_factory=list)
    endpoints: int = 0
    tables: int = 0
    tests: int = 0
    flags: list[str] = Field(default_factory=list)
    tenancy: str = "unknown"                                      # multi-tenant | single-tenant | unknown
    tenant_scoped_endpoints: int = 0
    sensitive_fields: list[str] = Field(default_factory=list)
    migrations: int = 0
    infra_files: int = 0
    ci_files: int = 0
    baseline_suites: list[str] = Field(default_factory=list)      # human: critical suites that always run
    critical_paths: list[str] = Field(default_factory=list)       # human: node ids that are business-critical
    slos: dict[str, Any] = Field(default_factory=dict)            # human: {"default": {"p95_ms": 500, "error_rate": 0.01}, "GET /x": {"p95_ms": 200}}
    dependencies: list[dict[str, Any]] = Field(default_factory=list)  # human/detected: [{name, kind: http|db|queue|cache, host, port, critical}]
    corrections: list[Correction] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)

    def apply_corrections(self) -> ProductProfile:
        for c in self.corrections:
            if hasattr(self, c.key) and c.key not in ("corrections",):
                setattr(self, c.key, c.value)
        return self


def detect_profile(store: GraphStore, snap: Snapshot, repo_root: Path, name: str | None = None) -> ProductProfile:
    nodes = store.nodes(snap.id)
    langs: dict[str, int] = {}
    for n in nodes:
        if n.type == NodeType.FILE and n.lang:
            langs[n.lang] = langs.get(n.lang, 0) + 1
    tiers: dict[str, int] = {}
    for t in snap.tiers.values():
        tiers[str(t)] = tiers.get(str(t), 0) + 1
    packages = {n.name for n in nodes if n.type == NodeType.PACKAGE}
    frameworks = sorted({FRAMEWORK_HINTS[p] for p in packages if p in FRAMEWORK_HINTS and FRAMEWORK_HINTS[p] not in ("pytest", "Vitest", "Jest", "Playwright", "Cypress")})
    tests = [n for n in nodes if n.type == NodeType.TEST]
    test_fw = sorted({str(n.attrs.get("framework", "")) for n in tests if n.attrs.get("framework")})
    endpoints = [n for n in nodes if n.type == NodeType.ENDPOINT]
    scoped = [e for e in endpoints if e.attrs.get("tenant_scoped")]
    tenancy = "multi-tenant" if scoped and len(scoped) >= max(1, len(endpoints) // 3) else ("single-tenant" if endpoints else "unknown")
    sensitive = sorted({f for n in nodes for f in (n.attrs.get("sensitive_fields") or n.attrs.get("sensitive_columns") or [])})
    files = [n for n in nodes if n.type == NodeType.FILE]
    assumptions = []
    if tenancy == "multi-tenant":
        assumptions.append("tenancy inferred from tenant_id parameters/filters; confirm with `qa product profile --set tenancy=...`")
    if not any(n.attrs.get("coverage_ratio") is not None for n in nodes if n.type == NodeType.SYMBOL):
        assumptions.append("no coverage imported; test mapping is static")
    return ProductProfile(
        product_id=snap.product_id, name=name or repo_root.name, repo_root=str(repo_root), branch=snap.branch, languages=langs, tiers=tiers,
        frameworks=frameworks, test_frameworks=test_fw, endpoints=len(endpoints), tables=len([n for n in nodes if n.type == NodeType.TABLE]),
        tests=len(tests), flags=sorted(n.name for n in nodes if n.type == NodeType.FLAG), tenancy=tenancy, tenant_scoped_endpoints=len(scoped),
        sensitive_fields=sensitive, migrations=len([n for n in nodes if n.type == NodeType.MIGRATION]),
        infra_files=len([f for f in files if f.attrs.get("infra")]), ci_files=len([f for f in files if f.attrs.get("ci")]), assumptions=assumptions)


def profile_path(workspace: Path, product_id: str) -> Path:
    return workspace / "products" / product_id / "profile.yaml"


def load_profile(workspace: Path, product_id: str) -> ProductProfile | None:
    p = profile_path(workspace, product_id)
    return ProductProfile.model_validate(yaml.safe_load(p.read_text())) if p.exists() else None


def save_profile(workspace: Path, profile: ProductProfile) -> Path:
    p = profile_path(workspace, profile.product_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(json.loads(profile.model_dump_json()), sort_keys=False))
    return p


def refresh_profile(workspace: Path, store: GraphStore, snap: Snapshot, repo_root: Path) -> ProductProfile:
    """Re-detect from the snapshot but keep human corrections, baseline suites and critical paths."""
    old = load_profile(workspace, snap.product_id)
    new = detect_profile(store, snap, repo_root, name=old.name if old else None)
    if old:
        new.corrections = old.corrections
        new.baseline_suites = old.baseline_suites
        new.slos, new.dependencies = old.slos, old.dependencies
        new.critical_paths = old.critical_paths
    new.apply_corrections()
    save_profile(workspace, new)
    return new


def correct(workspace: Path, product_id: str, key: str, value: Any, by: str = "human", reason: str = "") -> ProductProfile:
    prof = load_profile(workspace, product_id)
    if prof is None:
        raise FileNotFoundError(f"no profile for {product_id}; run `qa product onboard` first")
    if not hasattr(prof, key) or key == "corrections":
        raise KeyError(f"unknown profile field {key!r}")
    if isinstance(value, str) and isinstance(getattr(prof, key), list):
        value = [v.strip() for v in value.split(",") if v.strip()]
    elif isinstance(value, str) and isinstance(getattr(prof, key), int):
        value = int(value)
    prof.corrections = [c for c in prof.corrections if c.key != key] + [Correction(key=key, value=value, by=by, reason=reason)]
    prof.apply_corrections()
    save_profile(workspace, prof)
    return prof
