"""RigPulse FastAPI application with Milestone M3 incidents and Milestone M4 RBAC/OTel/DB."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from rigpulse.db import DatabaseBackend
from rigpulse.incidents import (
    add_incident_note,
    correlate_alerts_into_incidents,
    fetch_incident_summary,
    get_incident_detail,
    list_incidents,
    transition_incident,
)
from rigpulse.models import METRICS
from rigpulse.security import (
    Principal,
    create_api_key,
    is_auth_enforced,
    list_api_keys,
    require_role,
    resolve_principal,
    revoke_api_key,
)
from rigpulse.storage import fetch_alerts, fetch_series, rig_names, summary
from rigpulse.telemetry import install_telemetry


class CorrelateRequest(BaseModel):
    window_minutes: int = Field(60, ge=1, le=10080)


class IncidentTransitionRequest(BaseModel):
    status: str
    actor: str = "operator"
    note: str | None = None


class IncidentNoteRequest(BaseModel):
    note: str
    author: str = "operator"


class CreateApiKeyRequest(BaseModel):
    name: str
    role: str = "operator"


def create_app(
    db: str | Path | None = None,
    auth_enabled: bool | None = None,
) -> FastAPI:
    backend = DatabaseBackend(db if db is not None else os.getenv("RIGPULSE_DATABASE_URL", "rigpulse.db"))
    backend.initialize_schemas()
    db_target = backend.config.sqlite_path or backend.config.raw_target

    app = FastAPI(
        title="RigPulse Telemetry Lab",
        version="0.4.0",
        description="Industrial telemetry monitoring, anomaly detection, incident triage, and RBAC API",
    )
    app.state.db_path = db_target
    app.state.db_backend = backend
    app.state.auth_enabled = is_auth_enforced(auth_enabled)

    telemetry = install_telemetry(app)

    web_dir = Path(__file__).parent / "web"
    app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

    @app.get("/", include_in_schema=False)
    def dashboard():
        return FileResponse(web_dir / "index.html")

    @app.get("/health")
    def health():
        return {
            "status": "ok",
            "version": "0.4.0",
            "dialect": backend.dialect,
            "auth_enabled": app.state.auth_enabled,
        }

    @app.get("/metrics", include_in_schema=False)
    def prometheus_metrics():
        inc_sum = fetch_incident_summary(db_target) if backend.dialect == "sqlite" else None
        return PlainTextResponse(
            telemetry.render_prometheus(inc_sum),
            media_type="text/plain; version=0.0.4",
        )

    @app.get("/api/v1/auth/whoami")
    def whoami(principal: Principal = Depends(resolve_principal)):
        return {
            "auth_enabled": app.state.auth_enabled,
            "principal": principal.to_dict(),
        }

    @app.get("/api/v1/auth/keys")
    def get_keys(_: Principal = Depends(require_role("admin"))):
        return {"items": list_api_keys(db_target)}

    @app.post("/api/v1/auth/keys")
    def post_create_key(
        payload: CreateApiKeyRequest,
        _: Principal = Depends(require_role("admin")),
    ):
        try:
            return create_api_key(db_target, name=payload.name, role=payload.role)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.delete("/api/v1/auth/keys/{key_id}")
    def delete_revoke_key(
        key_id: str,
        _: Principal = Depends(require_role("admin")),
    ):
        try:
            return revoke_api_key(db_target, key_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/v1/system/backend")
    def system_backend(_: Principal = Depends(require_role("viewer"))):
        return backend.health_check()

    @app.get("/api/v1/telemetry/metrics")
    def telemetry_metrics(
        request: Request,
        _: Principal = Depends(require_role("viewer")),
    ):
        return request.app.state.telemetry.snapshot()

    @app.get("/api/v1/rigs")
    def rigs(_: Principal = Depends(require_role("viewer"))):
        return {"rigs": rig_names(db_target), "metrics": list(METRICS)}

    @app.get("/api/v1/summary")
    def get_summary(_: Principal = Depends(require_role("viewer"))):
        return summary(db_target)

    @app.get("/api/v1/alerts")
    def get_alerts(
        limit: int = Query(50, ge=1, le=500),
        rig_id: str | None = None,
        _: Principal = Depends(require_role("viewer")),
    ):
        return {"items": fetch_alerts(db_target, limit=limit, rig_id=rig_id)}

    @app.get("/api/v1/series")
    def series(
        rig_id: str,
        metric: str,
        limit: int = Query(240, ge=1, le=5000),
        _: Principal = Depends(require_role("viewer")),
    ):
        if metric not in METRICS:
            raise HTTPException(status_code=422, detail=f"metric must be one of {METRICS}")
        return {
            "rig_id": rig_id,
            "metric": metric,
            "points": fetch_series(db_target, rig_id, metric, limit),
        }

    @app.get("/api/v1/incidents/summary")
    def incidents_summary(_: Principal = Depends(require_role("viewer"))):
        return fetch_incident_summary(db_target)

    @app.get("/api/v1/incidents")
    def get_incidents(
        status: str | None = None,
        rig_id: str | None = None,
        limit: int = Query(50, ge=1, le=500),
        _: Principal = Depends(require_role("viewer")),
    ):
        return {"items": list_incidents(db_target, status=status, rig_id=rig_id, limit=limit)}

    @app.post("/api/v1/incidents/correlate")
    def correlate_incidents(
        payload: CorrelateRequest | None = None,
        _: Principal = Depends(require_role("operator")),
    ):
        req = payload or CorrelateRequest()
        return correlate_alerts_into_incidents(db_target, window_minutes=req.window_minutes)

    @app.get("/api/v1/incidents/{incident_id}")
    def incident_detail(
        incident_id: str,
        _: Principal = Depends(require_role("viewer")),
    ):
        detail = get_incident_detail(db_target, incident_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Incident '{incident_id}' not found")
        return detail

    @app.post("/api/v1/incidents/{incident_id}/transition")
    def post_incident_transition(
        incident_id: str,
        payload: IncidentTransitionRequest,
        _: Principal = Depends(require_role("operator")),
    ):
        try:
            return transition_incident(
                db_target,
                incident_id,
                payload.status,
                actor=payload.actor,
                note=payload.note,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/v1/incidents/{incident_id}/notes")
    def post_incident_note(
        incident_id: str,
        payload: IncidentNoteRequest,
        _: Principal = Depends(require_role("operator")),
    ):
        try:
            return add_incident_note(db_target, incident_id, payload.note, author=payload.author)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return app