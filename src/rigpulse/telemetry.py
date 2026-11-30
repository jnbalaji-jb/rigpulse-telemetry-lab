"""OpenTelemetry tracing and Prometheus/JSON metrics instrumentation for Milestone M4."""
from __future__ import annotations

import os
import secrets
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Request

try:
    from opentelemetry import trace as otel_trace  # type: ignore[import-not-found]
    from opentelemetry.sdk.resources import Resource  # type: ignore[import-not-found]
    from opentelemetry.sdk.trace import TracerProvider  # type: ignore[import-not-found]

    HAS_OTEL_SDK = True
except ImportError:
    otel_trace = None
    Resource = None
    TracerProvider = None
    HAS_OTEL_SDK = False


@dataclass(frozen=True)
class SpanRecord:
    trace_id: str
    span_id: str
    traceparent: str
    method: str
    path: str
    status_code: int
    duration_ms: float
    role: str
    recorded_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class TelemetryRegistry:
    """Thread-safe metrics and trace ring buffer with optional OpenTelemetry SDK bridge."""

    def __init__(self, service_name: str | None = None, max_spans: int = 100) -> None:
        self.service_name = service_name or os.getenv("RIGPULSE_OTEL_SERVICE_NAME", "rigpulse-api")
        self.started_at = datetime.now(UTC)
        self._lock = threading.Lock()
        self._spans: deque[SpanRecord] = deque(maxlen=max_spans)
        self._route_counts: dict[str, int] = {}
        self._route_errors: dict[str, int] = {}
        self._route_durations_ms: dict[str, list[float]] = {}
        self._tracer = self._init_otel_tracer()

    def _init_otel_tracer(self):
        if not HAS_OTEL_SDK or otel_trace is None or Resource is None or TracerProvider is None:
            return None
        provider = TracerProvider(resource=Resource.create({"service.name": self.service_name}))
        otel_trace.set_tracer_provider(provider)
        return otel_trace.get_tracer(self.service_name)

    def record_http_span(
        self,
        *,
        trace_id: str,
        span_id: str,
        method: str,
        path: str,
        status_code: int,
        duration_ms: float,
        role: str,
    ) -> SpanRecord:
        route_key = f"{method.upper()} {path}"
        traceparent = f"00-{trace_id}-{span_id}-01"
        span = SpanRecord(
            trace_id=trace_id,
            span_id=span_id,
            traceparent=traceparent,
            method=method.upper(),
            path=path,
            status_code=int(status_code),
            duration_ms=round(float(duration_ms), 3),
            role=role,
            recorded_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        with self._lock:
            self._spans.appendleft(span)
            self._route_counts[route_key] = self._route_counts.get(route_key, 0) + 1
            if status_code >= 400:
                self._route_errors[route_key] = self._route_errors.get(route_key, 0) + 1
            bucket = self._route_durations_ms.setdefault(route_key, [])
            bucket.append(span.duration_ms)
            if len(bucket) > 500:
                del bucket[: len(bucket) - 500]
        return span

    def snapshot(self) -> dict[str, Any]:
        now = datetime.now(UTC)
        uptime_seconds = round((now - self.started_at).total_seconds(), 2)
        with self._lock:
            total_requests = sum(self._route_counts.values())
            total_errors = sum(self._route_errors.values())
            routes: dict[str, dict[str, Any]] = {}
            for route, count in sorted(self._route_counts.items()):
                samples = sorted(self._route_durations_ms.get(route, []))
                avg_ms = round(sum(samples) / len(samples), 3) if samples else 0.0
                p95_idx = min(len(samples) - 1, int(len(samples) * 0.95)) if samples else 0
                p95_ms = round(samples[p95_idx], 3) if samples else 0.0
                routes[route] = {
                    "requests": count,
                    "errors": self._route_errors.get(route, 0),
                    "avg_ms": avg_ms,
                    "p95_ms": p95_ms,
                }
            recent_spans = [s.to_dict() for s in list(self._spans)[:20]]

        return {
            "service_name": self.service_name,
            "otel_sdk_active": HAS_OTEL_SDK,
            "uptime_seconds": uptime_seconds,
            "total_requests": total_requests,
            "total_errors": total_errors,
            "routes": routes,
            "recent_spans": recent_spans,
        }

    def render_prometheus(self, incident_summary: dict[str, Any] | None = None) -> str:
        snap = self.snapshot()
        lines = [
            "# HELP rigpulse_http_requests_total Total HTTP requests handled by RigPulse API.",
            "# TYPE rigpulse_http_requests_total counter",
            f'rigpulse_http_requests_total{{service="{self.service_name}"}} {snap["total_requests"]}',
            "# HELP rigpulse_http_request_errors_total Total HTTP 4xx/5xx responses.",
            "# TYPE rigpulse_http_request_errors_total counter",
            f'rigpulse_http_request_errors_total{{service="{self.service_name}"}} {snap["total_errors"]}',
        ]
        for route, stats in snap["routes"].items():
            safe_route = route.replace('"', '\\"')
            lines.append(
                f'rigpulse_route_duration_ms_avg{{route="{safe_route}"}} {stats["avg_ms"]}'
            )
        if incident_summary is not None:
            lines.extend(
                [
                    "# HELP rigpulse_incidents_total Total correlated incidents in store.",
                    "# TYPE rigpulse_incidents_total gauge",
                    f'rigpulse_incidents_total {int(incident_summary.get("total_incidents", 0))}',
                    "# HELP rigpulse_incidents_critical_active Active unresolved critical incidents.",
                    "# TYPE rigpulse_incidents_critical_active gauge",
                    f'rigpulse_incidents_critical_active {int(incident_summary.get("critical_active", 0))}',
                ]
            )
        return "\n".join(lines) + "\n"


def _parse_incoming_trace_id(request: Request) -> str:
    tp = request.headers.get("traceparent", "").strip()
    parts = tp.split("-")
    if len(parts) == 4 and len(parts[1]) == 32:
        return parts[1].lower()
    return secrets.token_hex(16)


def install_telemetry(app: FastAPI) -> TelemetryRegistry:
    """Attach W3C trace propagation and request latency middleware to `app`."""
    registry = TelemetryRegistry()
    app.state.telemetry = registry

    @app.middleware("http")
    async def _trace_middleware(request: Request, call_next):
        trace_id = _parse_incoming_trace_id(request)
        span_id = secrets.token_hex(8)
        start = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        principal = getattr(request.state, "principal", None)
        role = principal.role if principal is not None else "public"
        span = registry.record_http_span(
            trace_id=trace_id,
            span_id=span_id,
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            duration_ms=elapsed_ms,
            role=role,
        )
        response.headers["X-Trace-Id"] = span.trace_id
        response.headers["traceparent"] = span.traceparent
        return response

    return registry