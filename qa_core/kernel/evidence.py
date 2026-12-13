"""Evidence store with content addressing, execution manifests and Ed25519 runner attestation (plan §9)."""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from qa_core.schemas import Evidence, EvidenceKind, EvidenceStatus, ExecutionManifest, now


class RunnerIdentity:
    """Signing identity of a trusted runner. Key lives outside the sandbox."""

    def __init__(self, key_path: Path, identity: str):
        key_path.parent.mkdir(parents=True, exist_ok=True)
        if key_path.exists():
            self._priv = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        else:
            self._priv = Ed25519PrivateKey.generate()
            key_path.write_bytes(self._priv.private_bytes(serialization.Encoding.PEM,
                                                          serialization.PrivateFormat.PKCS8,
                                                          serialization.NoEncryption()))
            key_path.chmod(0o600)
        self.identity = identity

    @property
    def public_key(self) -> Ed25519PublicKey:
        return self._priv.public_key()

    def public_pem(self) -> str:
        return self.public_key.public_bytes(serialization.Encoding.PEM,
                                            serialization.PublicFormat.SubjectPublicKeyInfo).decode()

    def sign(self, data: bytes) -> str:
        return base64.b64encode(self._priv.sign(data)).decode()


def canonical_manifest_bytes(m: ExecutionManifest) -> bytes:
    d = m.model_dump(mode="json")
    d.pop("attestation", None)
    return json.dumps(d, sort_keys=True, separators=(",", ":")).encode()


def attest(m: ExecutionManifest, runner: RunnerIdentity) -> ExecutionManifest:
    sig = runner.sign(canonical_manifest_bytes(m))
    return m.model_copy(update={"attestation": sig, "runner_identity": runner.identity})


def verify_attestation(m: ExecutionManifest, public_key: Ed25519PublicKey) -> bool:
    if not m.attestation:
        return False
    try:
        public_key.verify(base64.b64decode(m.attestation), canonical_manifest_bytes(m))
        return True
    except InvalidSignature:
        return False


class EvidenceStore:
    def __init__(self, root: Path):
        self.root = root
        (root / "blobs").mkdir(parents=True, exist_ok=True)
        (root / "manifests").mkdir(parents=True, exist_ok=True)
        self._index: dict[str, Evidence] = {}
        self._manifests: dict[str, ExecutionManifest] = {}
        self._load()

    def _load(self) -> None:
        idx = self.root / "index.jsonl"
        if idx.exists():
            for line in idx.read_text().splitlines():
                if line.strip():
                    ev = Evidence.model_validate_json(line)
                    self._index[ev.id] = ev
        for p in (self.root / "manifests").glob("*.json"):
            m = ExecutionManifest.model_validate_json(p.read_text())
            self._manifests[m.job_id] = m

    def put(self, job_id: str, kind: EvidenceKind, data: bytes, source: str,
            labels: dict[str, str] | None = None) -> Evidence:
        sha = hashlib.sha256(data).hexdigest()
        blob = self.root / "blobs" / sha
        if not blob.exists():
            blob.write_bytes(data)
        ev = Evidence(job_id=job_id, kind=kind, uri=f"blob://{sha}", sha256=sha, size_bytes=len(data),
                      source=source, labels=labels or {})
        self._index[ev.id] = ev
        with (self.root / "index.jsonl").open("a") as f:
            f.write(ev.model_dump_json() + "\n")
        return ev

    def read(self, ev: Evidence) -> bytes:
        data = (self.root / "blobs" / ev.sha256).read_bytes()
        if hashlib.sha256(data).hexdigest() != ev.sha256:
            raise ValueError(f"evidence {ev.id} failed integrity check")
        return data

    def for_job(self, job_id: str) -> list[Evidence]:
        return [e for e in self._index.values() if e.job_id == job_id]

    def save_manifest(self, m: ExecutionManifest) -> None:
        (self.root / "manifests" / f"{m.job_id}.json").write_text(m.model_dump_json(indent=2))
        self._manifests[m.job_id] = m

    def manifest(self, job_id: str) -> ExecutionManifest | None:
        return self._manifests.get(job_id)

    def status_for(self, ev: Evidence, *, candidate_build: str | None, trusted_keys: dict[str, Ed25519PublicKey],
                   max_age: timedelta | None = None, impacted_changed_after: datetime | None = None, at: datetime | None = None) -> EvidenceStatus:
        """Freshness/compatibility/trust classification used by gates (plan §9)."""
        m = self._manifests.get(ev.job_id)
        if m is None or m.runner_identity not in trusted_keys or not verify_attestation(m, trusted_keys[m.runner_identity]):
            return EvidenceStatus.UNTRUSTED
        if ev.sha256 not in m.evidence_hashes:
            return EvidenceStatus.UNTRUSTED
        if candidate_build and m.application_build_digest != candidate_build:
            return EvidenceStatus.INCOMPATIBLE
        if max_age and (at or now()) - m.completed_at > max_age:
            return EvidenceStatus.STALE
        if impacted_changed_after and impacted_changed_after > m.completed_at:
            return EvidenceStatus.STALE
        return EvidenceStatus.FRESH
