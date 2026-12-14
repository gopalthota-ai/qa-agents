"""Container images for plugin workloads. Built once per content hash (network only at build time, never at run time)."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


class ImageBuildError(RuntimeError):
    pass


def docker_available() -> bool:
    """False when QA_DOCKER=off (plan-only mode, and the fast CI job) or when no Docker daemon answers."""
    if os.environ.get("QA_DOCKER", "").lower() in ("off", "0", "false", "no"):
        return False
    return shutil.which("docker") is not None and subprocess.run(["docker", "info"], capture_output=True, check=False, timeout=30).returncode == 0


def image_exists(tag: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", tag], capture_output=True, check=False, timeout=30).returncode == 0


def image_tag(prefix: str, dockerfile: str, context: dict[str, str]) -> str:
    h = hashlib.sha256(dockerfile.encode())
    for name in sorted(context):
        h.update(name.encode()); h.update(context[name].encode())
    return f"qa-{prefix}:{h.hexdigest()[:12]}"


def ensure_image(prefix: str, dockerfile: str, context: dict[str, str], *, timeout_s: int = 900, audit=None) -> str:
    """Return the image tag, building it when missing. `context` maps file name -> text (manifests only, never source)."""
    tag = image_tag(prefix, dockerfile, context)
    if image_exists(tag):
        return tag
    with tempfile.TemporaryDirectory(prefix="qa-image-") as tmp:
        ctx = Path(tmp)
        (ctx / "Dockerfile").write_text(dockerfile)
        for name, text in context.items():
            p = ctx / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        if audit:
            audit.record("kernel", "image.build", tag, prefix=prefix, files=sorted(context))
        proc = subprocess.run(["docker", "build", "-q", "-t", tag, str(ctx)], capture_output=True, text=True, check=False, timeout=timeout_s)
    if proc.returncode != 0:
        raise ImageBuildError(f"docker build failed for {tag}: {proc.stderr[-2000:]}")
    return tag


EXCLUDE_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "dist", "build", ".qa", ".tmp-docker-ws", ".bench-ws"}
MAX_CONTEXT_FILE = 2 * 1024 * 1024


def tree_hash(root: Path, extra: str = "") -> str:
    """Content hash of a source tree (excluding build/VCS directories): the identity of a product image."""
    h = hashlib.sha256(extra.encode())
    for p in sorted(root.rglob("*")):
        if any(part in EXCLUDE_DIRS for part in p.relative_to(root).parts) or not p.is_file() or p.stat().st_size > MAX_CONTEXT_FILE:
            continue
        h.update(str(p.relative_to(root)).encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


def ensure_image_dir(prefix: str, dockerfile: str, source_root: Path, *, timeout_s: int = 900, audit=None) -> str:
    """Build (once per source tree content) an image whose build context is the product source. Used for the product under test;
    network is available during the build only, and the image never contains credentials (none are in the tree by policy)."""
    tag = f"qa-{prefix}:{tree_hash(source_root, dockerfile)}"
    if image_exists(tag):
        return tag
    with tempfile.TemporaryDirectory(prefix="qa-image-") as tmp:
        ctx = Path(tmp) / "ctx"
        shutil.copytree(source_root, ctx, ignore=shutil.ignore_patterns(*EXCLUDE_DIRS, "*.sqlite", "*.db", ".env*"))
        (ctx / "Dockerfile").write_text(dockerfile)
        if audit:
            audit.record("kernel", "image.build", tag, prefix=prefix, source=str(source_root))
        proc = subprocess.run(["docker", "build", "-q", "-t", tag, str(ctx)], capture_output=True, text=True, check=False, timeout=timeout_s)
    if proc.returncode != 0:
        raise ImageBuildError(f"docker build failed for {tag}: {proc.stderr[-2000:]}")
    return tag


def ensure_pulled(image: str, *, timeout_s: int = 900, audit=None) -> str:
    """Pull a third-party tool image once (network at prepare time only)."""
    if image_exists(image):
        return image
    if audit:
        audit.record("kernel", "image.pull", image)
    proc = subprocess.run(["docker", "pull", "-q", image], capture_output=True, text=True, check=False, timeout=timeout_s)
    if proc.returncode != 0:
        raise ImageBuildError(f"docker pull failed for {image}: {proc.stderr[-1000:]}")
    return image
