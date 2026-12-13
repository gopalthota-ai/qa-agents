"""Execution profiles (plan §12.3) loaded from config/profiles.yaml."""
from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from qa_core.paths import DATA

DEFAULT_PROFILES = DATA / "config" / "profiles.yaml"


class ExecutionProfile(BaseModel):
    name: str
    tiers: list[str] = Field(default_factory=lambda: ["T1", "T2"])
    max_revisions: int = 0
    auditor: str = "never"  # never | high_risk | recommendation | always
    token_budget: int = 60000
    wallclock_s: int = 300
    max_loaded_models: int = 1

    def allows(self, tier: str) -> bool:
        return tier in self.tiers


def load_profiles(path: Path | None = None) -> dict[str, ExecutionProfile]:
    doc = yaml.safe_load((path or DEFAULT_PROFILES).read_text()) or {}
    return {name: ExecutionProfile(name=name, **body) for name, body in (doc.get("profiles") or {}).items()}


def get_profile(name: str, path: Path | None = None) -> ExecutionProfile:
    profiles = load_profiles(path)
    if name not in profiles:
        raise KeyError(f"unknown profile {name!r}; known: {sorted(profiles)}")
    return profiles[name]
