"""Container images for plugin workloads. Built once per content hash (network only at build time, never at run time)."""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import tempfile
from pathlib import Path


class ImageBuildError(RuntimeError):
    pass


def docker_available() -> bool:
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
