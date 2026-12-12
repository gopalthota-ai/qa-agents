"""Small shell snippets shared by first-party plugins (POSIX sh, GNU coreutils/tar inside Debian-based images)."""
from __future__ import annotations

import shlex


def copy_tree(src: str, dst: str, excludes: tuple[str, ...] = (".git", "node_modules", ".venv", "__pycache__")) -> str:
    """Return a shell snippet copying ``src`` into ``dst`` without the excluded directories.

    GNU tar exits 1 (not 0) when a directory's metadata changes while it is read, which happens routinely on
    bind mounts from macOS/Windows hosts; the archive is still complete, so exit status 1 is tolerated.
    """
    ex = " ".join(f"--exclude={shlex.quote(e)}" for e in excludes)
    return (f"mkdir -p {shlex.quote(dst)} && (tar -C {shlex.quote(src)} --warning=no-file-changed {ex} -cf - . || [ $? -eq 1 ]) "
            f"| tar -C {shlex.quote(dst)} -xf -")


def link_node_modules(deps: str, app: str) -> str:
    """Expose a pre-installed ``node_modules`` to ``app`` while keeping the directory itself writable (tool caches)."""
    nm = shlex.quote(f"{app}/node_modules")
    return (f"mkdir -p {nm} && for d in {shlex.quote(deps)}/node_modules/* {shlex.quote(deps)}/node_modules/.bin; do "
            f"[ -e \"$d\" ] && ln -sfn \"$d\" {nm}/; done; true")
