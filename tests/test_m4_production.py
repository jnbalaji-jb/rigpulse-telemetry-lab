from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rigpulse.api import create_app
from rigpulse.cli import main as cli_main
from rigpulse.db import DatabaseBackend, translate_sql_for_dialect
from rigpulse.incidents import correlate_alerts_into_incidents
from rigpulse.security import create_api_key, revoke_api_key


def test_rbac_enforces_viewer_operator_admin_roles(tmp_path: Path) -> None:
    db = tmp_path / "m4_rbac.db"
    correlate_alerts_into_incidents(
        db,
        alerts=[
            {
                "id": 1,
                "rig_id": "RIG-001",
                "observed_at": "2026-01-08T09:00:00Z",
                "metric": "temperature_c",
                "detector": "operating_limit",
                "severity": "critical",
            }
        ],
    )

    viewer = create_api_key(db, name="read-only-analyst", role="viewer")
    operator = create_api_key(db, name="shift-operator", role="operator")
    admin = create_api_key(db, name="platform-admin", role="admin")

    app = create_app(db, auth_enabled=True)
    client = TestClient(app)

    # Unauthenticated request to protected endpoint returns 401
    unauth = client.get("/api/v1/incidents")
    assert unauth.status_code == 401

    # Invalid token returns 401
    bad_key = client.get("/api/v1/incidents", headers={"X-API-Key": "rp_invalid_token_12345"})
    assert bad_key.status_code == 401

    # Viewer can read incidents and inspect whoami, but cannot mutate state (403)
    v_headers = {"X-API-Key": viewer["api_key"]}
    who = client.get("/api/v1/auth/whoami", headers=v_headers)
    assert who.status_code == 200
    assert who.json()["principal"]["role"] == "viewer"

    inc_resp = client.get("/api/v1/incidents", headers=v_headers)
    assert inc_resp.status_code == 200
    incident_id = inc_resp.json()["items"][0]["incident_id"]

    forbidden_trans = client.post(
        f"/api/v1/incidents/{incident_id}/transition",
        headers=v_headers,
        json={"status": "acknowledged"},
    )
    assert forbidden_trans.status_code == 403

    # Operator can transition incidents, but cannot manage API keys (403)
    op_headers = {"Authorization": f"Bearer {operator['api_key']}"}
    ok_trans = client.post(
        f"/api/v1/incidents/{incident_id}/transition",
        headers=op_headers,
        json={"status": "acknowledged", "actor": "shift-operator"},
    )
    assert ok_trans.status_code == 200
    assert ok_trans.json()["status"] == "acknowledged"

    forbidden_keys = client.get("/api/v1/auth/keys", headers=op_headers)
    assert forbidden_keys.status_code == 403

    # Admin can list, create, and revoke API keys
    adm_headers = {"X-API-Key": admin["api_key"]}
    created_resp = client.post(
        "/api/v1/auth/keys",
        headers=adm_headers,
        json={"name": "temp-viewer", "role": "viewer"},
    )
    assert created_resp.status_code == 200
    temp_key = created_resp.json()

    keys_list = client.get("/api/v1/auth/keys", headers=adm_headers)
    assert keys_list.status_code == 200
    assert len(keys_list.json()["items"]) == 4

    revoke_api_key(db, temp_key["key_id"])
    revoked_attempt = client.get(
        "/api/v1/incidents",
        headers={"X-API-Key": temp_key["api_key"]},
    )
    assert revoked_attempt.status_code == 401


def test_telemetry_tracing_and_prometheus_metrics(tmp_path: Path) -> None:
    db = tmp_path / "m4_otel.db"
    client = TestClient(create_app(db))

    incoming_trace = "4bf92f3577b34da6a3ce929d0e0e4736"
    resp = client.get(
        "/api/v1/summary",
        headers={"traceparent": f"00-{incoming_trace}-00f067aa0ba902b7-01"},
    )
    assert resp.status_code == 200
    assert resp.headers["X-Trace-Id"] == incoming_trace
    assert resp.headers["traceparent"].startswith(f"00-{incoming_trace}-")

    metrics_json = client.get("/api/v1/telemetry/metrics")
    assert metrics_json.status_code == 200
    snap = metrics_json.json()
    assert snap["total_requests"] >= 1
    assert "GET /api/v1/summary" in snap["routes"]

    prom = client.get("/metrics")
    assert prom.status_code == 200
    assert "rigpulse_http_requests_total" in prom.text
    assert "rigpulse_incidents_total" in prom.text


def test_database_backend_abstraction_and_cli(tmp_path: Path) -> None:
    sqlite_db = tmp_path / "m4_backend.db"
    backend = DatabaseBackend(f"sqlite:///{sqlite_db}")
    init_res = backend.initialize_schemas()
    assert init_res["dialect"] == "sqlite"

    health = backend.health_check()
    assert health["status"] == "ok"
    assert "api_keys" in health["tables"]
    assert "incidents" in health["tables"]

    pg_backend = DatabaseBackend("postgresql://rigpulse:secret@db.internal:5432/rigpulse")
    assert pg_backend.dialect == "postgresql"
    assert pg_backend.config.redacted_target() == "postgresql://rigpulse:***@db.internal:5432/rigpulse"

    translated = translate_sql_for_dialect(
        "CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT); SELECT * FROM t WHERE name = ?",
        "postgresql",
    )
    assert "BIGSERIAL PRIMARY KEY" in translated
    assert "%s" in translated

    assert cli_main(["db", "init", "--target", str(sqlite_db)]) == 0
    assert cli_main(["db", "status", "--target", str(sqlite_db)]) == 0
    assert cli_main(["auth", "create-key", "--name", "cli-admin", "--role", "admin", "--db", str(sqlite_db)]) == 0
    assert cli_main(["auth", "list-keys", "--db", str(sqlite_db)]) == 0

    with pytest.raises(ValueError):
        translate_sql_for_dialect("SELECT 1", "oracle")


def test_env_bootstrap_keys_work_when_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "m4_env.db"
    monkeypatch.setenv("RIGPULSE_API_KEYS", '{"rp_bootstrap_viewer_token":"viewer"}')
    client = TestClient(create_app(db, auth_enabled=True))

    resp = client.get("/api/v1/auth/whoami", headers={"X-API-Key": "rp_bootstrap_viewer_token"})
    assert resp.status_code == 200
    assert resp.json()["principal"]["role"] == "viewer"
    assert os.getenv("RIGPULSE_API_KEYS") is not None