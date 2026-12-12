"""Login, sessions and token refresh. Passwords are hashed with sha256+salt (demo only)."""
from __future__ import annotations

import hashlib
import secrets
import time
from dataclasses import dataclass

from fastapi import APIRouter, Header, HTTPException

from .cache import TTLCache
from .db import get_db
from .models import LoginRequest, TokenResponse
from .observability import incr

router = APIRouter(prefix="/auth", tags=["auth"])
SESSION_TTL_S = 3600
_session_cache = TTLCache(ttl_s=30)


@dataclass
class Session:
    token: str
    user_id: str
    tenant_id: str
    role: str
    expires_at: float


def hash_password(password: str, salt: str = "ref-app") -> str:
    return hashlib.sha256(f"{salt}:{password}".encode()).hexdigest()


def _issue(user_id: str, tenant_id: str) -> str:
    token = secrets.token_urlsafe(32)
    get_db().execute("INSERT INTO sessions (token, user_id, tenant_id, expires_at) VALUES (?, ?, ?, ?)",
                     (token, user_id, tenant_id, time.time() + SESSION_TTL_S))
    return token


def load_session(token: str) -> Session | None:
    cached = _session_cache.get(token)
    if isinstance(cached, Session):
        return cached
    row = get_db().one(
        "SELECT s.token, s.user_id, s.tenant_id, s.expires_at, u.role FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token = ? AND s.revoked = 0", (token,))
    if row is None or row["expires_at"] < time.time():
        return None
    s = Session(row["token"], row["user_id"], row["tenant_id"], row["role"], row["expires_at"])
    _session_cache.set(token, s)
    return s


def current_session(authorization: str | None = Header(default=None)) -> Session:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    s = load_session(authorization.removeprefix("Bearer "))
    if s is None:
        raise HTTPException(401, "invalid or expired session")
    return s


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest) -> TokenResponse:
    row = get_db().one("SELECT id, tenant_id, password_hash FROM users WHERE email = ?", (body.email,))
    if row is None or row["password_hash"] != hash_password(body.password):
        incr("auth.login.failed")
        raise HTTPException(401, "bad credentials")
    incr("auth.login.ok")
    return TokenResponse(token=_issue(row["id"], row["tenant_id"]), expires_in=SESSION_TTL_S)


@router.post("/refresh", response_model=TokenResponse)
def refresh(authorization: str | None = Header(default=None)) -> TokenResponse:
    s = current_session(authorization)
    get_db().execute("UPDATE sessions SET revoked = 1 WHERE token = ?", (s.token,))
    _session_cache.invalidate(s.token)
    return TokenResponse(token=_issue(s.user_id, s.tenant_id), expires_in=SESSION_TTL_S)


@router.post("/logout", status_code=204)
def logout(authorization: str | None = Header(default=None)) -> None:
    s = current_session(authorization)
    get_db().execute("UPDATE sessions SET revoked = 1 WHERE token = ?", (s.token,))
    _session_cache.invalidate(s.token)
