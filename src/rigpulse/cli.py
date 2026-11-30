"""CLI commands are deterministic and operate on user-controlled local or DSN targets."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from rigpulse.backtest import run_experiment_comparison
from rigpulse.db import DatabaseBackend
from rigpulse.detection import detect
from rigpulse.drift import drift_report
from rigpulse.evaluation import evaluate
from rigpulse.features import export_features
from rigpulse.incidents import (
    add_incident_note,
    correlate_alerts_into_incidents,
    fetch_incident_summary,
    get_incident_detail,
    list_incidents,
    transition_incident,
)
from rigpulse.ingest import ingest_csv
from rigpulse.ml import ModelConfig, train_model
from rigpulse.security import create_api_key, list_api_keys, revoke_api_key
from rigpulse.simulate import generate
from rigpulse.storage import summary


def emit(data: dict, output: str | None = None) -> None:
    result = json.dumps(data, indent=2)
    if output:
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(result + "\n", encoding="utf-8")
    print(result)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rigpulse", description="Industrial telemetry reliability lab")
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("generate", help="create reproducible synthetic readings and ground truth")
    a.add_argument("--out", default="demo_data")
    a.add_argument("--rigs", type=int, default=4)
    a.add_argument("--hours", type=int, default=240)
    a.add_argument("--seed", type=int, default=42)
    a = sub.add_parser("ingest", help="validate CSV and idempotently load it into SQLite")
    a.add_argument("path")
    a.add_argument("--db", default="rigpulse.db")
    a = sub.add_parser("detect", help="compute explainable rules + past-only robust z + optional ML")
    a.add_argument("--db", default="rigpulse.db")
    a.add_argument("--window", type=int, default=48)
    a.add_argument("--min-history", type=int, default=16)
    a.add_argument("--z-threshold", type=float, default=4.5)
    a.add_argument("--model", default=None, help="optional path to trained Isolation Forest artifact")
    a = sub.add_parser("summary", help="read API-style dashboard summary")
    a.add_argument("--db", default="rigpulse.db")
    a.add_argument("--out", default=None)
    a = sub.add_parser("drift", help="compare early/late windows using PSI")
    a.add_argument("--db", default="rigpulse.db")
    a.add_argument("--out", default=None)
    a = sub.add_parser("evaluate", help="evaluate alert accuracy against synthetic labels")
    a.add_argument("--db", default="rigpulse.db")
    a.add_argument("--truth", required=True)
    a.add_argument("--out", default=None)
    a = sub.add_parser("features", help="export causal, multivariate sensor features to CSV")
    a.add_argument("--db", default="rigpulse.db")
    a.add_argument("--out", default="reports/features.csv")
    a.add_argument("--bucket-minutes", type=int, default=60)
    a.add_argument("--window", type=int, default=12)
    a = sub.add_parser("train", help="fit multivariate Isolation Forest on causal training history")
    a.add_argument("--db", default="rigpulse.db")
    a.add_argument("--out", default="models/isolation_forest.json")
    a.add_argument("--train-fraction", type=float, default=0.6)
    a.add_argument("--bucket-minutes", type=int, default=60)
    a.add_argument("--window", type=int, default=12)
    a.add_argument("--contamination", type=float, default=0.04)
    a.add_argument("--seed", type=int, default=42)
    a = sub.add_parser("compare", help="run temporal and leave-one-rig-out baseline vs ML experiment")
    a.add_argument("--db", default="rigpulse.db")
    a.add_argument("--truth", required=True)
    a.add_argument("--out", default="reports/m1_comparison.json")
    a.add_argument("--bucket-minutes", type=int, default=60)
    a.add_argument("--window", type=int, default=12)
    a.add_argument("--contamination", type=float, default=0.04)
    a.add_argument("--seed", type=int, default=42)
    a = sub.add_parser("demo", help="generate, ingest, train, detect, evaluate in a single run")
    a.add_argument("--db", default="rigpulse.db")
    a.add_argument("--out", default="demo_data")
    a.add_argument("--rigs", type=int, default=4)
    a.add_argument("--hours", type=int, default=240)
    a.add_argument("--seed", type=int, default=42)
    a = sub.add_parser("serve", help="start dashboard + RBAC/OTel API server")
    a.add_argument("--db", default="rigpulse.db")
    a.add_argument("--host", default="127.0.0.1")
    a.add_argument("--port", type=int, default=8000)
    a.add_argument("--enforce-auth", action="store_true", help="require API keys for all API routes")

    inc = sub.add_parser("incidents", help="correlate alerts into incidents and manage lifecycle")
    inc_sub = inc.add_subparsers(dest="incident_command", required=True)

    inc_corr = inc_sub.add_parser("correlate", help="group correlated alerts into incidents")
    inc_corr.add_argument("--db", default="rigpulse.db")
    inc_corr.add_argument("--window-minutes", type=int, default=60)

    inc_list = inc_sub.add_parser("list", help="list tracked incidents")
    inc_list.add_argument("--db", default="rigpulse.db")
    inc_list.add_argument("--status", default=None)
    inc_list.add_argument("--rig-id", default=None)
    inc_list.add_argument("--limit", type=int, default=50)

    inc_show = inc_sub.add_parser("show", help="show full incident detail, alerts, and notes")
    inc_show.add_argument("incident_id")
    inc_show.add_argument("--db", default="rigpulse.db")

    inc_trans = inc_sub.add_parser("transition", help="transition incident lifecycle state")
    inc_trans.add_argument("incident_id")
    inc_trans.add_argument(
        "--status",
        required=True,
        choices=["open", "acknowledged", "investigating", "resolved"],
    )
    inc_trans.add_argument("--actor", default="operator")
    inc_trans.add_argument("--note", default=None)
    inc_trans.add_argument("--db", default="rigpulse.db")

    inc_note = inc_sub.add_parser("note", help="append an analyst note to an incident")
    inc_note.add_argument("incident_id")
    inc_note.add_argument("--note", required=True)
    inc_note.add_argument("--actor", default="operator")
    inc_note.add_argument("--db", default="rigpulse.db")

    inc_sum = inc_sub.add_parser("summary", help="summarize incident counts by status")
    inc_sum.add_argument("--db", default="rigpulse.db")

    auth = sub.add_parser("auth", help="manage RBAC API keys (viewer, operator, admin)")
    auth_sub = auth.add_subparsers(dest="auth_command", required=True)

    auth_create = auth_sub.add_parser("create-key", help="create a new hashed RBAC API key")
    auth_create.add_argument("--name", required=True)
    auth_create.add_argument("--role", default="operator", choices=["viewer", "operator", "admin"])
    auth_create.add_argument("--db", default="rigpulse.db")

    auth_list = auth_sub.add_parser("list-keys", help="list stored API key metadata")
    auth_list.add_argument("--db", default="rigpulse.db")

    auth_rev = auth_sub.add_parser("revoke-key", help="revoke an existing API key by ID")
    auth_rev.add_argument("key_id")
    auth_rev.add_argument("--db", default="rigpulse.db")

    db_cmd = sub.add_parser("db", help="inspect or initialize SQLite or PostgreSQL backend")
    db_sub = db_cmd.add_subparsers(dest="db_command", required=True)

    db_init = db_sub.add_parser("init", help="initialize schemas on SQLite path or PostgreSQL DSN")
    db_init.add_argument("--target", default=None)

    db_stat = db_sub.add_parser("status", help="check backend connection and table readiness")
    db_stat.add_argument("--target", default=None)

    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    command = args.command
    if command == "generate":
        emit(generate(args.out, args.rigs, args.hours, args.seed))
    elif command == "ingest":
        emit(ingest_csv(args.path, args.db))
    elif command == "detect":
        emit(detect(args.db, args.window, args.min_history, args.z_threshold, args.model))
    elif command == "summary":
        emit(summary(args.db), args.out)
    elif command == "drift":
        emit(drift_report(args.db), args.out)
    elif command == "evaluate":
        emit(evaluate(args.db, args.truth), args.out)
    elif command == "features":
        emit(export_features(args.db, args.out, args.bucket_minutes, args.window))
    elif command == "train":
        cfg = ModelConfig(
            bucket_minutes=args.bucket_minutes,
            window=args.window,
            contamination=args.contamination,
            seed=args.seed,
        )
        emit(train_model(args.db, args.out, args.train_fraction, cfg))
    elif command == "compare":
        cfg = ModelConfig(
            bucket_minutes=args.bucket_minutes,
            window=args.window,
            contamination=args.contamination,
            seed=args.seed,
        )
        emit(run_experiment_comparison(args.db, args.truth, args.out, cfg))
    elif command == "demo":
        generated = generate(args.out, args.rigs, args.hours, args.seed)
        loaded = ingest_csv(generated["telemetry_path"], args.db)
        model_path = Path(args.out) / "isolation_forest.json"
        trained = train_model(args.db, model_path, train_fraction=0.6)
        scored = detect(args.db, model_path=model_path)
        metrics = evaluate(args.db, generated["truth_path"])
        comparison = run_experiment_comparison(args.db, generated["truth_path"])
        emit(
            {
                "generation": generated,
                "ingestion": loaded,
                "training": trained,
                "detection": scored,
                "evaluation": metrics,
                "comparison": comparison,
                "summary": summary(args.db),
                "drift": drift_report(args.db),
            }
        )
    elif command == "serve":
        import uvicorn

        from rigpulse.api import create_app

        auth_flag = True if args.enforce_auth else None
        print(f"Serving RigPulse v0.4.0 at http://{args.host}:{args.port}")
        uvicorn.run(
            create_app(args.db, auth_enabled=auth_flag),
            host=args.host,
            port=args.port,
            log_level="info",
        )
    elif command == "incidents":
        sub_cmd = args.incident_command
        if sub_cmd == "correlate":
            emit(correlate_alerts_into_incidents(args.db, window_minutes=args.window_minutes))
        elif sub_cmd == "list":
            emit({"items": list_incidents(args.db, args.status, args.rig_id, args.limit)})
        elif sub_cmd == "show":
            detail = get_incident_detail(args.db, args.incident_id)
            if detail is None:
                raise SystemExit(f"Incident '{args.incident_id}' not found")
            emit(detail)
        elif sub_cmd == "transition":
            emit(
                transition_incident(
                    args.db,
                    args.incident_id,
                    args.status,
                    actor=args.actor,
                    note=args.note,
                )
            )
        elif sub_cmd == "note":
            emit(add_incident_note(args.db, args.incident_id, args.note, author=args.actor))
        elif sub_cmd == "summary":
            emit(fetch_incident_summary(args.db))
    elif command == "auth":
        sub_cmd = args.auth_command
        if sub_cmd == "create-key":
            emit(create_api_key(args.db, name=args.name, role=args.role))
        elif sub_cmd == "list-keys":
            emit({"items": list_api_keys(args.db)})
        elif sub_cmd == "revoke-key":
            emit(revoke_api_key(args.db, args.key_id))
    elif command == "db":
        backend = DatabaseBackend(args.target)
        if args.db_command == "init":
            emit(backend.initialize_schemas())
        elif args.db_command == "status":
            emit(backend.health_check())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())