"""API key authentication and Role-Based Access Control (RBAC) for Milestone M4."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

VALID_ROLES = ("viewer", "operator", "admin")

ROLE_RANK: dict[str, int] = {
    "viewer": 1,
    "operator": 2,
    "admin": 3,
}


@dataclass(frozen=True)
class Principal:
    subject: str
    role: str
    auth_method: str
    key_id: str | None = None

    def can(self, min_role: str) -> bool:
        return ROLE_RANK.get(self.role, 0) >= ROLE_RANK.get(min_role, 99)

    def to_dict(self) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "role": self.role,
            "auth_method": self.auth_method,
            "key_id": self.key_id,
        }


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.strip().encode("utf-8")).hexdigest()


def is_auth_enforced(explicit: bool | None = None) -> bool:
    if explicit is not None:
        return explicit
    raw = os.getenv("RIGPULSE_AUTH_ENABLED", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _connect(db: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    return conn


def ensure_auth_schema(db: str | Path) -> None:
    """Create the M4 API key store if not already present."""
    with _connect(db) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS api_keys (
                key_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                role TEXT NOT NULL,
                key_prefix TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                revoked_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_api_keys_hash
                ON api_keys (key_hash);
            """
        )


def create_api_key(
    db: str | Path,
    name: str,
    role: str = "operator",
    raw_key: str | None = None,
) -> dict[str, Any]:
    """Generate and persist a hashed API key for the requested RBAC role."""
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("API key name cannot be empty")
    norm_role = role.strip().lower()
    if norm_role not in VALID_ROLES:
        raise ValueError(f"Invalid role '{role}'. Must be one of {VALID_ROLES}.")

    ensure_auth_schema(db)
    token = raw_key.strip() if raw_key else f"rp_{secrets.token_urlsafe(24)}"
    if len(token) < 8:
        raise ValueError("API key must be at least 8 characters long")

    key_id = f"KEY-{secrets.token_hex(4).upper()}"
    prefix = token[:8]
    digest = hash_api_key(token)
    created_at = _utc_now_iso()

    with _connect(db) as conn:
        conn.execute(
            """
            INSERT INTO api_keys (key_id, name, role, key_prefix, key_hash, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (key_id, clean_name, norm_role, prefix, digest, created_at),
        )

    return {
        "key_id": key_id,
        "name": clean_name,
        "role": norm_role,
        "prefix": prefix,
        "api_key": token,
        "created_at": created_at,
    }


def list_api_keys(db: str | Path) -> list[dict[str, Any]]:
    """Return metadata for stored API keys without exposing raw secrets."""
    ensure_auth_schema(db)
    with _connect(db) as conn:
        rows = conn.execute(
            """
            SELECT key_id, name, role, key_prefix, created_at, revoked_at
            FROM api_keys
            ORDER BY created_at DESC, key_id ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def revoke_api_key(db: str | Path, key_id: str) -> dict[str, Any]:
    """Mark an API key as revoked so future requests using it receive HTTP 401."""
    ensure_auth_schema(db)
    now_iso = _utc_now_iso()
    with _connect(db) as conn:
        row = conn.execute(
            "SELECT key_id, name, role, key_prefix, created_at, revoked_at FROM api_keys WHERE key_id = ?",
            (key_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown key_id: {key_id}")
        if row["revoked_at"] is None:
            conn.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE key_id = ?",
                (now_iso, key_id),
            )
        updated = conn.execute(
            "SELECT key_id, name, role, key_prefix, created_at, revoked_at FROM api_keys WHERE key_id = ?",
            (key_id,),
        ).fetchone()
    assert updated is not None
    return dict(updated)


def _lookup_env_key(raw_token: str) -> Principal | None:
    raw_cfg = os.getenv("RIGPULSE_API_KEYS", "").strip()
    if not raw_cfg:
        return None
    try:
        mapping = json.loads(raw_cfg)
    except json.JSONDecodeError:
        return None
    if not isinstance(mapping, dict):
        return None
    role = mapping.get(raw_token)
    if isinstance(role, str) and role.lower() in VALID_ROLES:
        return Principal(
            subject=f"env:{role.lower()}",
            role=role.lower(),
            auth_method="env_api_key",
            key_id="ENV-BOOTSTRAP",
        )
    return None


def authenticate_token(db: str | Path, raw_token: str) -> Principal | None:
    """Validate an API token against environment keys or the SQLite key store."""
    env_principal = _lookup_env_key(raw_token)
    if env_principal is not None:
        return env_principal

    ensure_auth_schema(db)
    digest = hash_api_key(raw_token)
    with _connect(db) as conn:
        row = conn.execute(
            """
            SELECT key_id, name, role, revoked_at
            FROM api_keys
            WHERE key_hash = ?
            """,
            (digest,),
        ).fetchone()
    if row is None or row["revoked_at"] is not None:
        return None
    role = str(row["role"]).lower()
    if role not in VALID_ROLES:
        return None
    return Principal(
        subject=str(row["name"]),
        role=role,
        auth_method="api_key",
        key_id=str(row["key_id"]),
    )


def _extract_bearer_or_header_token(request: Request) -> str | None:
    header_key = request.headers.get("X-API-Key", "").strip()
    if header_key:
        return header_key
    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    return None


def resolve_principal(request: Request) -> Principal:
    """FastAPI dependency resolving the current caller's Principal and RBAC role."""
    db: str | Path = getattr(request.app.state, "db_path", "rigpulse.db")
    enforced: bool = getattr(request.app.state, "auth_enabled", False)

    token = _extract_bearer_or_header_token(request)
    if token is not None:
        principal = authenticate_token(db, token)
        if principal is None:
            raise HTTPException(
                status_code=401,
                detail="Invalid or revoked API key",
                headers={"WWW-Authenticate": "Bearer"},
            )
        request.state.principal = principal
        return principal

    if enforced:
        raise HTTPException(
            status_code=401,
            detail="Authentication required: supply X-API-Key or Authorization: Bearer <token>",
            headers={"WWW-Authenticate": "Bearer"},
        )

    principal = Principal(subject="local-dev", role="admin", auth_method="anonymous_local")
    request.state.principal = principal
    return principal


def require_role(min_role: str):
    """Return a FastAPI dependency enforcing at least `min_role` permission."""
    if min_role not in VALID_ROLES:
        raise ValueError(f"Unknown RBAC role: {min_role}")

    def _guard(principal: Principal = Depends(resolve_principal)) -> Principal:
        if not principal.can(min_role):
            raise HTTPException(
                status_code=403,
                detail=f"Forbidden: role '{principal.role}' requires '{min_role}' privileges",
            )
        return principal

    return _guard