"""Portability runs (plan §14 Phase 6): onboard public repositories the platform was never tuned on, then analyze their latest change.
Reports language tiers, graph size, resolution and test mapping, onboarding time and blind spots - the honest depth per repository."""
from __future__ import annotations

import json
import subprocess
import tempfile
import time
from pathlib import Path

from intelligence.graph.model import EdgeType, NodeType
from intelligence.service import IntelligenceService
from qa_core.orchestration.change_workflow import run_change_workflow

REPO = Path(__file__).resolve().parents[1]


def run_portability(repos: dict[str, Path]) -> list[dict]:
    out = []
    for name, path in repos.items():
        row: dict = {"repo": name, "sha": subprocess.run(["git", "-C", str(path), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False).stdout.strip()}
        with tempfile.TemporaryDirectory(prefix="qa-port-") as tmp:
            svc = IntelligenceService(Path(tmp))
            t0 = time.time()
            try:
                snap, prof = svc.onboard(path, product_id=name)
                row["onboard_s"] = round(time.time() - t0, 1)
                s = svc.store
                tiers: dict[str, int] = {}
                for t in snap.tiers.values():
                    tiers[f"tier{t}"] = tiers.get(f"tier{t}", 0) + 1
                tests = s.nodes(snap.id, type=NodeType.TEST)
                covered = {e.src for e in s.edges(snap.id, type=EdgeType.COVERS)}
                row.update(files=snap.stats.get("files"), tiers=tiers, frameworks=prof.frameworks, endpoints=len(s.nodes(snap.id, type=NodeType.ENDPOINT)),
                           tables=len(s.nodes(snap.id, type=NodeType.TABLE)), tests=len(tests), tests_mapped=len([t for t in tests if t.id in covered]),
                           dependencies=[n.name for n in s.nodes(snap.id, type=NodeType.DEPENDENCY)][:10],
                           resolution={k.removeprefix("resolution_"): v for k, v in snap.stats.items() if k.startswith("resolution_")},
                           tenancy=prof.tenancy)
                t1 = time.time()
                pkg = run_change_workflow(svc, name, "HEAD~1", "HEAD", profile="quick", gateway=None, title="latest commit")
                row["change"] = {"seconds": round(time.time() - t1, 1), "files": len(pkg.changeset.files), "symbols": len(pkg.changeset.symbols),
                                 "impacted": len(pkg.impact_summary.get("impacted", [])), "risk": str(pkg.risk.level),
                                 "mandatory": [d.capability_id for d in pkg.applicability.decisions if d.classification.value == "MANDATORY"][:12],
                                 "unknown": len([d for d in pkg.applicability.decisions if d.classification.value == "UNKNOWN"]),
                                 "regression_selected": f"{len(pkg.regression.selected)}/{pkg.regression.total_tests}",
                                 "blind_spots": len(pkg.blind_spots) if hasattr(pkg, "blind_spots") else None}
                row["ok"] = True
            except Exception as e:  # noqa: BLE001
                row.update(ok=False, error=f"{type(e).__name__}: {e}"[:400])
        out.append(row)
    return out


def render(rows: list[dict]) -> str:
    L = ["# Portability runs", "", "Public repositories the platform was not tuned on: onboarding, then the change workflow on the latest commit.", "",
         "| Repository | Commit | Files | Tiers | Frameworks | Endpoints | Tables | Tests (mapped) | Onboard s | Latest change: impacted / mandatory / unknown |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if not r.get("ok"):
            L.append(f"| {r['repo']} | {r['sha']} | ERROR: {r.get('error')} |||||||| |")
            continue
        c = r["change"]
        L.append(f"| {r['repo']} | {r['sha']} | {r['files']} | {', '.join(f'{k} {v}' for k, v in sorted(r['tiers'].items()))} | {', '.join(r['frameworks']) or '-'} | "
                 f"{r['endpoints']} | {r['tables']} | {r['tests']} ({r['tests_mapped']}) | {r['onboard_s']} | {c['impacted']} / {len(c['mandatory'])} / {c['unknown']} |")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    import sys

    base = Path(sys.argv[1])
    rows = run_portability({p.name: p for p in sorted(base.iterdir()) if (p / ".git").exists()})
    (REPO / "benchmarks" / "baselines" / "portability.json").write_text(json.dumps(rows, indent=2))
    (REPO / "benchmarks" / "baselines" / "portability.md").write_text(render(rows))
    print(render(rows))
