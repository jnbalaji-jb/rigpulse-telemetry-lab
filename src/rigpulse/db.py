"""Multi-backend database configuration and SQLite / PostgreSQL support for Milestone M4."""
from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

from rigpulse.incidents import ensure_incident_schema
from rigpulse.security import ensure_auth_schema
from rigpulse.storage import initialize as initialize_sqlite_core

POSTGRES_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS readings (
        id BIGSERIAL PRIMARY KEY,
        rig_id TEXT NOT NULL,
        metric TEXT NOT NULL,
        observed_at TEXT NOT NULL,
        value DOUBLE PRECISION NOT NULL,
        UNIQUE (rig_id, metric, observed_at)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS alerts (
        id BIGSERIAL PRIMARY KEY,
        reading_id BIGINT NOT NULL REFERENCES readings(id) ON DELETE CASCADE,
        detector TEXT NOT NULL,
        severity TEXT NOT NULL,
        score DOUBLE PRECISION NOT NULL,
        explanation TEXT NOT NULL,
        UNIQUE (reading_id, detector)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS stream_checkpoints (
        stream_name TEXT PRIMARY KEY,
        watermark_utc TEXT NOT NULL,
        processed_count BIGINT NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS incidents (
        incident_id TEXT PRIMARY KEY,
        rig_id TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open',
        severity TEXT NOT NULL DEFAULT 'warning',
        title TEXT NOT NULL,
        summary TEXT NOT NULL,
        alert_count INTEGER NOT NULL DEFAULT 0,
        detectors_json TEXT NOT NULL DEFAULT '[]',
        metrics_json TEXT NOT NULL DEFAULT '[]',
        opened_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        acknowledged_by TEXT,
        acknowledged_at TEXT,
        resolved_by TEXT,
        resolved_at TEXT
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS incident_alerts (
        alert_key TEXT PRIMARY KEY,
        incident_id TEXT NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
        rig_id TEXT NOT NULL,
        observed_at TEXT NOT NULL,
        metric TEXT NOT NULL,
        detector TEXT NOT NULL,
        severity TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        linked_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS incident_notes (
        note_id BIGSERIAL PRIMARY KEY,
        incident_id TEXT NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
        author TEXT NOT NULL,
        action TEXT NOT NULL,
        note TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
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
    """,
)


@dataclass(frozen=True)
class DatabaseConfig:
    dialect: str
    raw_target: str
    sqlite_path: str | None = None
    postgres_dsn: str | None = None

    @classmethod
    def from_target(cls, target: str | Path | None = None) -> DatabaseConfig:
        resolved = (
            str(target)
            if target is not None
            else os.getenv("RIGPULSE_DATABASE_URL", "rigpulse.db")
        ).strip()
        lower = resolved.lower()
        if lower.startswith(("postgresql://", "postgres://")):
            return cls(
                dialect="postgresql",
                raw_target=resolved,
                postgres_dsn=resolved,
            )
        if lower.startswith("sqlite:///"):
            path_part = resolved[len("sqlite:///") :] or "rigpulse.db"
            return cls(
                dialect="sqlite",
                raw_target=resolved,
                sqlite_path=path_part,
            )
        return cls(
            dialect="sqlite",
            raw_target=resolved,
            sqlite_path=resolved,
        )

    def redacted_target(self) -> str:
        if self.dialect != "postgresql" or not self.postgres_dsn:
            return self.sqlite_path or self.raw_target
        parsed = urlparse(self.postgres_dsn)
        if parsed.password:
            user = parsed.username or ""
            host = parsed.hostname or "localhost"
            port = f":{parsed.port}" if parsed.port else ""
            netloc = f"{user}:***@{host}{port}"
            return urlunparse(parsed._replace(netloc=netloc))
        return self.postgres_dsn


def translate_sql_for_dialect(sql: str, dialect: str) -> str:
    """Adapt SQLite parameter placeholders and DDL keywords for PostgreSQL."""
    if dialect == "sqlite":
        return sql
    if dialect != "postgresql":
        raise ValueError(f"Unsupported SQL dialect: {dialect}")

    adapted = re.sub(
        r"INTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT",
        "BIGSERIAL PRIMARY KEY",
        sql,
        flags=re.IGNORECASE,
    )
    adapted = re.sub(
        r"INSERT\s+OR\s+IGNORE\s+INTO",
        "INSERT INTO",
        adapted,
        flags=re.IGNORECASE,
    )
    adapted = adapted.replace("?", "%s")
    return adapted


def _open_postgres_connection(dsn: str):
    try:
        import psycopg  # type: ignore[import-not-found]

        return psycopg.connect(dsn)
    except ImportError:
        try:
            import psycopg2  # type: ignore[import-not-found]

            return psycopg2.connect(dsn)
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL backend requested, but neither 'psycopg' nor 'psycopg2' is installed. "
                "Install with: pip install 'rigpulse-telemetry-lab[postgres]'"
            ) from exc


class DatabaseBackend:
    """Unified operational wrapper across SQLite and PostgreSQL backends."""

    def __init__(self, target: str | Path | None = None) -> None:
        self.config = DatabaseConfig.from_target(target)

    @property
    def dialect(self) -> str:
        return self.config.dialect

    def initialize_schemas(self) -> dict[str, Any]:
        if self.config.dialect == "sqlite":
            assert self.config.sqlite_path is not None
            initialize_sqlite_core(self.config.sqlite_path)
            ensure_incident_schema(self.config.sqlite_path)
            ensure_auth_schema(self.config.sqlite_path)
            return {
                "status": "initialized",
                "dialect": "sqlite",
                "target": self.config.redacted_target(),
            }

        assert self.config.postgres_dsn is not None
        conn = _open_postgres_connection(self.config.postgres_dsn)
        try:
            with conn:
                with conn.cursor() as cur:
                    for stmt in POSTGRES_SCHEMA_STATEMENTS:
                        cur.execute(stmt)
        finally:
            conn.close()
        return {
            "status": "initialized",
            "dialect": "postgresql",
            "target": self.config.redacted_target(),
        }

    def health_check(self) -> dict[str, Any]:
        if self.config.dialect == "sqlite":
            assert self.config.sqlite_path is not None
            with sqlite3.connect(self.config.sqlite_path) as conn:
                conn.execute("SELECT 1").fetchone()
                tables = [
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
                    ).fetchall()
                ]
            return {
                "status": "ok",
                "dialect": "sqlite",
                "target": self.config.redacted_target(),
                "tables": tables,
            }

        assert self.config.postgres_dsn is not None
        conn = _open_postgres_connection(self.config.postgres_dsn)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                    ORDER BY table_name
                    """
                )
                tables = [r[0] for r in cur.fetchall()]
        finally:
            conn.close()
        return {
            "status": "ok",
            "dialect": "postgresql",
            "target": self.config.redacted_target(),
            "tables": tables,
        }