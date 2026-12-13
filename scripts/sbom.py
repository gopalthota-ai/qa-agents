"""Software bill of materials (CycloneDX 1.5 JSON) for a qa-agents release: the Python environment and the web UI's npm lockfile.
Also writes a license review table that flags copyleft and unknown licenses for a human decision.

    uv run python scripts/sbom.py dist/"""
from __future__ import annotations

import json
import re
import sys
import uuid
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
COPYLEFT = re.compile(r"\b(A?GPL|LGPL|MPL|EPL|CDDL|SSPL|EUPL|OSL)\b", re.IGNORECASE)


def _py_license(d: metadata.Distribution) -> str:
    m = d.metadata
    expr = m.get("License-Expression")
    if expr:
        return expr
    lic = (m.get("License") or "").strip()
    if lic and len(lic) < 80 and "\n" not in lic:
        return lic
    classifiers = [c.split("::")[-1].strip() for c in m.get_all("Classifier") or [] if c.startswith("License ::")]
    return "; ".join(classifiers) or "UNKNOWN"


def python_components() -> list[dict]:
    out = []
    for d in sorted(metadata.distributions(), key=lambda d: (d.metadata["Name"] or "").lower()):
        name = d.metadata["Name"]
        if not name or name == "qa-agents":
            continue
        out.append({"type": "library", "name": name, "version": d.version, "purl": f"pkg:pypi/{name.lower()}@{d.version}",
                    "licenses": [{"license": {"name": _py_license(d)}}]})
    return out


def npm_components(lock: Path) -> list[dict]:
    if not lock.exists():
        return []
    data = json.loads(lock.read_text())
    out = []
    for key, p in sorted((data.get("packages") or {}).items()):
        if not key.startswith("node_modules/"):
            continue
        name = key.split("node_modules/")[-1]
        out.append({"type": "library", "name": name, "version": p.get("version", ""), "purl": f"pkg:npm/{name}@{p.get('version', '')}",
                    "licenses": [{"license": {"name": p.get("license") or "UNKNOWN"}}], "scope": "optional" if p.get("dev") else "required"})
    return out


def main(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    comps = python_components() + npm_components(REPO / "web" / "package-lock.json")
    version = metadata.version("qa-agents") if any(d.metadata["Name"] == "qa-agents" for d in metadata.distributions()) else "0.0.0"
    bom = {"bomFormat": "CycloneDX", "specVersion": "1.5", "serialNumber": f"urn:uuid:{uuid.uuid4()}", "version": 1,
           "metadata": {"timestamp": datetime.now(UTC).isoformat(), "component": {"type": "application", "name": "qa-agents", "version": version}},
           "components": comps}
    (out_dir / "sbom.cdx.json").write_text(json.dumps(bom, indent=1))
    rows = []
    for c in comps:
        lic = c["licenses"][0]["license"]["name"]
        flag = "copyleft: review" if COPYLEFT.search(lic) else ("unknown: review" if lic == "UNKNOWN" else "")
        rows.append((c["purl"].split(":")[1].split("/")[0], c["name"], c["version"], lic, flag))
    review = ["# Dependency license review", "", f"{len(rows)} components · {sum(1 for r in rows if r[4])} need a human decision", "",
              "| Ecosystem | Package | Version | License | Note |", "|---|---|---|---|---|"]
    review += [f"| {e} | {n} | {v} | {lic[:60]} | {f} |" for e, n, v, lic, f in sorted(rows, key=lambda r: (not r[4], r[0], r[1].lower()))]
    (out_dir / "license-review.md").write_text("\n".join(review) + "\n")
    print(f"{len(comps)} components -> {out_dir / 'sbom.cdx.json'}; review needed for {sum(1 for r in rows if r[4])}")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "dist"))
