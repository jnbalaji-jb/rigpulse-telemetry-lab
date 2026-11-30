# RigPulse — Industrial Telemetry Reliability Lab

**A real, extensible Python software engineering project for observing, testing, and improving industrial time-series reliability.**

[![Python CI](https://github.com/jnbalaji-jb/rigpulse-telemetry-lab/actions/workflows/tests.yml/badge.svg)](https://github.com/jnbalaji-jb/rigpulse-telemetry-lab/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688)
![Release](https://img.shields.io/badge/status-v0.4.0%20all%20milestones%20complete-brightgreen)
![License](https://img.shields.io/badge/license-MIT-green)

> **Project status: `v0.4.0` (Milestones M1, M2, M3 & M4 complete).** A runnable telemetry reliability lab with univariate baselines, causal multivariate Isolation Forest anomaly detection (M1), event-time streaming ingestion with watermarks and checkpoints (M2), alert correlation and incident lifecycle triage with a dashboard UI (M3), and RBAC authentication, PostgreSQL backend support, OpenTelemetry tracing, and Docker Compose deployment (M4). Uses synthetic data and illustrative operating limits only. It is **not an industrial safety or control system**.

![RigPulse browser dashboard walkthrough on synthetic telemetry](docs/assets/dashboard-preview.gif)

## The problem

Oilfield and other industrial equipment emits temperature, pressure, vibration, and flow readings. Anomalies can be subtle, context-dependent, and difficult to troubleshoot. This project explores a modular monitoring platform with **interpretable detectors, leak-free multivariate ML, reproducible experiments, resilient streaming ingestion, structured incident workflows, and production-ready RBAC and observability**.

Unlike a single notebook, RigPulse is an installable Python package with a CLI, REST API, SQLite/PostgreSQL persistence, a browser UI, automated tests, CI, and container deployment configs.

## What works today

| Capability | Status | Implementation |
| --- | --- | --- |
| Reproducible time-series simulation | ✅ Implemented | Seeded generator, separate synthetic event labels |
| Data-quality validation | ✅ Implemented | ISO 8601 UTC conversion, finite values, sensor schema |
| Idempotent CSV ingestion | ✅ Implemented | SQLite uniqueness constraints and transactions |
| Explainable operating-limit alerts | ✅ Implemented | Configured example limits per metric |
| Statistical anomaly detection | ✅ Implemented | Rolling median + MAD, past observations only |
| Time-aligned causal features | ✅ Implemented | `rigpulse features` / `docs/FEATURE_ENGINEERING.md` |
| Multivariate anomaly ML (M1) | ✅ Implemented | Leak-free Isolation Forest, temporal & LORO backtesting (`rigpulse train` / `rigpulse compare`) |
| Distribution drift report | ✅ Implemented | Quantile-bin PSI early vs late comparison |
| Offline quantitative evaluation | ✅ Implemented | Precision, recall, F1, PR-AUC, false alerts/rig-day on synthetic events |
| Interactive telemetry dashboard | ✅ Implemented | Responsive vanilla JS + inline SVG + Incident triage & RBAC role bar |
| REST API and documentation | ✅ Implemented | FastAPI and `/docs` |
| Automated tests and GitHub CI | ✅ Implemented | pytest / Python 3.11 and 3.12 |
| Event-time streaming & checkpoints (M2) | ✅ Implemented | Typed `StreamEnvelope`, mock MQTT/Kafka connectors, `BoundedEventQueue`, watermarks, SQLite checkpoints (`src/rigpulse/streaming.py`) |
| Alert correlation & incident workflows (M3) | ✅ Implemented | Per-rig alert grouping, lifecycle states (`open`, `acknowledged`, `investigating`, `resolved`), analyst notes, API, CLI & dashboard UI (`src/rigpulse/incidents.py`) |
| RBAC, Postgres, telemetry / deployment (M4) | ✅ Implemented | Hashed API key RBAC (`src/rigpulse/security.py`), SQLite/PostgreSQL backend (`src/rigpulse/db.py`), W3C OpenTelemetry & `/metrics` (`src/rigpulse/telemetry.py`), `Dockerfile` & `compose.yaml` |

## Quick start (Windows PowerShell, macOS or Linux)

Prerequisites: **Python 3.11+**, Git. No cloud account or paid API needed.

```bash
git clone [https://github.com/jnbalaji-jb/rigpulse-telemetry-lab.git](https://github.com/jnbalaji-jb/rigpulse-telemetry-lab.git)
cd rigpulse-telemetry-lab
python -m venv .venv