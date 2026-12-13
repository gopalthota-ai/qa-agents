"""Workspaces and API tokens. A token maps to exactly one workspace; every request is confined to it (storage paths, products, jobs).
Tokens are stored only as SHA-256 hashes; the plaintext is shown once at creation."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from qa_core.schemas.common import now

WS_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")


@dataclass
class Principal:
    workspace: str
    name: str
    role: str  # admin | member | viewer


class TokenStore:
    def __init__(self, root: Path):
        self.root = root
        self.path = root / "tokens.json"

    def _load(self) -> dict:
        return json.loads(self.path.read_text()) if self.path.exists() else {}

    def _save(self, data: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        tmp.chmod(0o600)
        tmp.replace(self.path)

    def create(self, workspace: str, name: str, role: str = "member") -> str:
        if not WS_ID.match(workspace):
            raise ValueError("workspace id: lowercase letters, digits and dashes")
        if role not in ("admin", "member", "viewer"):
            raise ValueError("role must be admin, member or viewer")
        token = "qa_" + secrets.token_urlsafe(32)
        data = self._load()
        data[hashlib.sha256(token.encode()).hexdigest()] = {"workspace": workspace, "name": name, "role": role, "created_at": now().isoformat()}
        self._save(data)
        return token

    def resolve(self, token: str) -> Principal | None:
        rec = self._load().get(hashlib.sha256(token.encode()).hexdigest())
        return Principal(rec["workspace"], rec["name"], rec["role"]) if rec else None

    def revoke(self, token: str) -> bool:
        data = self._load()
        gone = data.pop(hashlib.sha256(token.encode()).hexdigest(), None)
        self._save(data)
        return gone is not None


def workspace_dir(root: Path, workspace: str) -> Path:
    if not WS_ID.match(workspace):
        raise ValueError("bad workspace id")
    p = (root / "workspaces" / workspace).resolve()
    if (root / "workspaces").resolve() not in p.parents:
        raise ValueError("workspace path escapes the root")
    return p
