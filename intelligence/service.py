"""Workspace-level facade used by the CLI, API and workflows: one graph store per workspace, products by id."""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from .assessment import ProductAssessment, assess, render_markdown
from .coverage_import import import_coverage_json, import_lcov
from .graph.model import Snapshot
from .graph.store import GraphStore
from .indexer import Indexer
from .profile import ProductProfile, correct, load_profile, refresh_profile


class ProductRegistryError(ValueError):
    pass


class IntelligenceService:
    def __init__(self, workspace: Path):
        self.workspace = workspace
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.store = GraphStore(workspace / "graph.sqlite")
        self._products_file = workspace / "products.yaml"

    # -- product registry ------------------------------------------------------------------------
    def products(self) -> dict[str, dict]:
        if not self._products_file.exists():
            return {}
        return yaml.safe_load(self._products_file.read_text()) or {}

    def register(self, product_id: str, repo_root: Path, branch: str | None = None) -> None:
        prods = self.products()
        prods[product_id] = {**{k: v for k, v in (prods.get(product_id) or {}).items() if k == "config"},
                             "repo_root": str(repo_root.resolve()), "branch": branch}
        self._products_file.write_text(yaml.safe_dump(prods, sort_keys=True))

    def unregister(self, product_id: str) -> None:
        """Forget a product registration (snapshots stay in the store; used for temporary patch worktrees)."""
        prods = self.products()
        if prods.pop(product_id, None) is not None:
            self._products_file.write_text(yaml.safe_dump(prods, sort_keys=True))

    def product_config(self, product_id: str) -> dict:
        """Everything a human configured about the product beyond its path: `service` (how to run it in the sandbox), `slos`,
        `dependencies`, `migrations`. Detection fills gaps and marks them assumed."""
        return dict(self.products().get(product_id, {}).get("config") or {})

    def set_product_config(self, product_id: str, key: str, value) -> dict:
        prods = self.products()
        if product_id not in prods:
            raise ProductRegistryError(f"unknown product {product_id!r}")
        cfg = dict(prods[product_id].get("config") or {})
        cfg[key] = value
        prods[product_id]["config"] = cfg
        self._products_file.write_text(yaml.safe_dump(prods, sort_keys=True))
        return cfg

    def repo_root(self, product_id: str) -> Path:
        prods = self.products()
        if product_id not in prods:
            raise ProductRegistryError(f"unknown product {product_id!r}; run `qa product onboard <path> --product {product_id}`")
        return Path(prods[product_id]["repo_root"])

    # -- indexing --------------------------------------------------------------------------------
    def onboard(self, repo_root: Path, product_id: str | None = None, branch: str | None = None, progress=None) -> tuple[Snapshot, ProductProfile]:
        product_id = product_id or repo_root.resolve().name
        self.register(product_id, repo_root, branch)
        snap = Indexer(self.store, repo_root, product_id, branch=branch, progress=progress).index()
        prof = refresh_profile(self.workspace, self.store, snap, repo_root.resolve())
        return snap, prof

    # -- products without code yet (requirements only) -------------------------------------------
    def create_requirements_product(self, product_id: str) -> Snapshot:
        """A product that starts from its requirements: no repository yet. It gets an empty snapshot so requirement analyses
        (review, test strategy, designed cases, traceability) work; mapping to code and running tests wait for `attach_repo`."""
        if product_id in self.products():
            raise ProductRegistryError(f"product {product_id!r} already exists")
        placeholder = self.workspace / "products" / product_id / "no-code"
        placeholder.mkdir(parents=True, exist_ok=True)
        prods = self.products()
        prods[product_id] = {"repo_root": str(placeholder.resolve()), "branch": None, "requirements_only": True}
        self._products_file.write_text(yaml.safe_dump(prods, sort_keys=True))
        snap = Indexer(self.store, placeholder, product_id).index()
        refresh_profile(self.workspace, self.store, snap, placeholder.resolve())
        return snap

    def is_requirements_only(self, product_id: str) -> bool:
        return bool(self.products().get(product_id, {}).get("requirements_only"))

    def attach_repo(self, product_id: str, repo_root: Path, branch: str | None = None, progress=None) -> tuple[Snapshot, ProductProfile]:
        """Give a requirements-only product its code: register the repository (configuration and analyses are kept) and index it."""
        prods = self.products()
        if product_id not in prods:
            raise ProductRegistryError(f"unknown product {product_id!r}")
        rec = dict(prods[product_id])
        rec.update({"repo_root": str(repo_root.resolve()), "branch": branch})
        rec.pop("requirements_only", None)
        prods[product_id] = rec
        self._products_file.write_text(yaml.safe_dump(prods, sort_keys=True))
        snap = Indexer(self.store, repo_root, product_id, branch=branch, progress=progress).index()
        prof = refresh_profile(self.workspace, self.store, snap, repo_root.resolve())
        return snap, prof

    def require_code(self, product_id: str, what: str) -> None:
        """Refuse work that needs source code on a product that has only requirements so far."""
        if self.is_requirements_only(product_id):
            raise ProductRegistryError(f"{what} needs the product's code, and {product_id!r} has only requirements so far; "
                                       f"attach its repository first (`qa product attach {product_id} <path>`, or Attach repository in the web UI)")

    def refresh(self, product_id: str, full: bool = False, progress=None) -> Snapshot:
        root = self.repo_root(product_id)
        base = None if full else self.store.latest_snapshot(product_id)
        snap = Indexer(self.store, root, product_id, progress=progress).index(base=base)
        refresh_profile(self.workspace, self.store, snap, root)
        return snap

    def latest(self, product_id: str) -> Snapshot:
        snap = self.store.latest_snapshot(product_id)
        if snap is None:
            raise ProductRegistryError(f"product {product_id!r} has no snapshot; run `qa product onboard`")
        return snap

    def import_coverage(self, product_id: str, path: Path, prefix: str = "") -> dict:
        snap = self.latest(product_id)
        stats = import_lcov(self.store, snap.id, path, prefix) if path.suffix in (".info", ".lcov") else import_coverage_json(self.store, snap.id, path, prefix)
        # recompute mapping/impact scores and clear the no_coverage blind spot
        ix = Indexer(self.store, self.repo_root(product_id), product_id)
        snap.scores = ix._scores(snap, {k.removeprefix("resolution_"): v for k, v in snap.stats.items() if k.startswith("resolution_") and k != "resolution_total"})
        snap.scores.snapshot_fresh = True
        snap.blind_spots = [b for b in snap.blind_spots if b.kind != "no_coverage"]
        self.store.save_snapshot(snap)
        return stats

    # -- profile / assessment --------------------------------------------------------------------
    def profile(self, product_id: str) -> ProductProfile | None:
        return load_profile(self.workspace, product_id)

    def correct_profile(self, product_id: str, key: str, value, reason: str = "") -> ProductProfile:
        return correct(self.workspace, product_id, key, value, reason=reason)

    def assess(self, product_id: str) -> tuple[ProductAssessment, str]:
        snap = self.latest(product_id)
        a = assess(self.store, snap, self.repo_root(product_id), self.workspace)
        out_dir = self.workspace / "products" / product_id / "assessments"
        out_dir.mkdir(parents=True, exist_ok=True)
        md = render_markdown(a)
        (out_dir / f"{snap.id}.md").write_text(md)
        (out_dir / f"{snap.id}.json").write_text(json.dumps(json.loads(a.model_dump_json()), indent=1))
        return a, md
