"""Knowledge graph contracts. Ids are stable strings so goldens and reports can name nodes."""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field

from qa_core.schemas.common import ConfidenceScores, Provenance, QAModel, now


class NodeType(StrEnum):
    FILE = "file"
    MODULE = "module"
    SYMBOL = "symbol"          # function, method, class
    ENDPOINT = "endpoint"      # "METHOD /path"
    TABLE = "table"
    TEST = "test"
    FLAG = "flag"
    COMPONENT = "component"    # UI component / client
    PACKAGE = "package"        # external dependency
    DEPENDENCY = "dependency"  # external service the code calls (HTTP API, broker, cache, third-party)
    BOUNDARY = "boundary"      # tenant boundary, auth boundary
    MIGRATION = "migration"
    CONFIG = "config"
    REQUIREMENT = "requirement"


class EdgeType(StrEnum):
    CONTAINS = "CONTAINS"
    IMPORTS = "IMPORTS"
    CALLS = "CALLS"
    ROUTES_TO = "ROUTES_TO"    # endpoint -> handler symbol
    READS = "READS"            # symbol -> table
    WRITES = "WRITES"
    COVERS = "COVERS"          # test -> symbol/endpoint
    GUARDED_BY = "GUARDED_BY"  # symbol -> flag
    SCOPED_BY = "SCOPED_BY"    # symbol/endpoint -> boundary
    CONSUMES = "CONSUMES"      # client symbol -> endpoint
    DEPENDS_ON = "DEPENDS_ON"  # module -> package
    MIGRATES = "MIGRATES"      # migration -> table
    CO_CHANGES = "CO_CHANGES"  # file <-> file (history)
    RENDERS = "RENDERS"        # endpoint/component -> component
    DEFINES = "DEFINES"        # symbol -> table (ORM model)


class Node(QAModel):
    id: str
    type: NodeType
    name: str
    path: str | None = None            # repo-relative file path
    span: tuple[int, int] | None = None  # 1-based inclusive line span
    lang: str | None = None
    tier: int | None = None            # analysis depth tier of the originating file
    attrs: dict[str, Any] = Field(default_factory=dict)


class Edge(QAModel):
    src: str
    dst: str
    type: EdgeType
    provenance: Provenance = Provenance.STATIC
    confidence: float = Field(ge=0, le=1, default=1.0)
    path: str | None = None            # file that produced this edge (for invalidation)
    attrs: dict[str, Any] = Field(default_factory=dict)


class BlindSpot(QAModel):
    kind: str          # unsupported_language | dynamic_dispatch | parse_error | no_coverage | generated_skipped | ...
    path: str | None = None
    detail: str = ""
    count: int = 1


class Snapshot(QAModel):
    id: str
    product_id: str
    branch: str
    sha: str
    analyzed_at: datetime = Field(default_factory=now)
    analyzer_version: str
    file_hashes: dict[str, str] = Field(default_factory=dict)   # relpath -> sha256
    tiers: dict[str, int] = Field(default_factory=dict)         # relpath -> tier
    scores: ConfidenceScores = Field(default_factory=ConfidenceScores)
    blind_spots: list[BlindSpot] = Field(default_factory=list)
    stats: dict[str, int] = Field(default_factory=dict)
    partial: bool = False
