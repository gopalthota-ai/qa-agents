"""Load and validate the Quality Capability Registry from registry/*.yaml."""
from __future__ import annotations

from pathlib import Path

import yaml

from qa_core.schemas.registry import Domain, QualityCapability, Registry

DEFAULT_REGISTRY_DIR = Path(__file__).resolve().parents[2] / "registry"


class RegistryError(ValueError):
    pass


def load_registry(registry_dir: Path | None = None) -> Registry:
    root = registry_dir or DEFAULT_REGISTRY_DIR
    version = (root / "VERSION").read_text().strip()
    caps: list[QualityCapability] = []
    seen: set[str] = set()
    for path in sorted(root.glob("*.yaml")):
        doc = yaml.safe_load(path.read_text()) or {}
        domain = Domain(doc["domain"])
        defaults = doc.get("defaults", {})
        for raw in doc.get("capabilities", []):
            merged = {**defaults, **raw, "domain": domain}
            cap = QualityCapability.model_validate(merged)
            if cap.id in seen:
                raise RegistryError(f"duplicate capability id {cap.id!r} in {path.name}")
            seen.add(cap.id)
            caps.append(cap)
    if not caps:
        raise RegistryError(f"no capabilities found under {root}")
    return Registry(registry_version=version, capabilities=caps)
