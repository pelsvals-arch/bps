"""Read-only REST API over BetDash research data.

Intentionally local/read-only: no bet placement, no collector control,
no external paid APIs. Surfaces data already stored in the local SQLite DB.

Run with:

    PYTHONPATH=src python -m betdash.app.api --port 8000

or via uvicorn directly:

    PYTHONPATH=src uvicorn betdash.app.api:app --port 8000
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Query

from betdash.config import Settings
from betdash.db.repository import Repository

app = FastAPI(title="BetDash Research API", version="1.0.0")


def _repo(settings: Settings | None = None) -> Repository:
    settings = settings or Settings()
    return Repository(settings.db_path, init=False)


def _utcnow_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@app.get("/health")
def health() -> dict[str, Any]:
    """Basic liveness probe."""
    return {"status": "ok", "utcnow": _utcnow_iso()}


@app.get("/status")
def status(settings_path: str | None = Query(default=None, alias="db_path")) -> dict[str, Any]:
    """Repository status: adapter freshness, snapshot counts, maintenance state."""
    settings = Settings(db_path=settings_path) if settings_path else Settings()
    repo = _repo(settings)
    payload = repo.status()
    payload["db_path"] = settings.db_path
    payload["utcnow"] = _utcnow_iso()
    return payload


@app.get("/adapters")
def adapters(
    settings_path: str | None = Query(default=None, alias="db_path"),
) -> list[dict[str, Any]]:
    """Per-bookmaker adapter health: status, last_success, error_count, freshness."""
    settings = Settings(db_path=settings_path) if settings_path else Settings()
    repo = _repo(settings)
    with repo.connection(ensure_schema=False, read_only=True) as conn:
        rows = conn.execute(
            """
            SELECT bookmaker, status, last_success, error_count, adapter_version,
                   last_error, rows_last_poll, payload_hash, freshness_sec,
                   rows_parsed, rows_dropped, parse_errors
            FROM adapter_health
            ORDER BY bookmaker
            """
        ).fetchall()
    return [dict(row) for row in rows]


@app.get("/predictions")
def predictions(
    limit: int = Query(default=50, ge=1, le=500),
    model_run_id: str | None = Query(default=None),
    settings_path: str | None = Query(default=None, alias="db_path"),
) -> list[dict[str, Any]]:
    """Recent predictions across runs (or a single run)."""
    settings = Settings(db_path=settings_path) if settings_path else Settings()
    repo = _repo(settings)
    with repo.connection(ensure_schema=False, read_only=True) as conn:
        query = """
            SELECT model_run_id, event_uid, market, outcome, line, model_prob, odds_decimal,
                   bookmaker, observed_at, event_start_at, created_at, reasons_json
            FROM predictions
        """
        params: list[Any] = []
        if model_run_id is not None:
            query += " WHERE model_run_id = ?"
            params.append(model_run_id)
        query += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(query, params).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        raw = item.pop("reasons_json", None)
        reasons: list[str] = []
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    reasons = [str(x) for x in parsed if str(x).strip()]
            except Exception:
                reasons = []
        item["reasons"] = reasons
        out.append(item)
    return out


@app.get("/signals")
def signals(
    limit: int = Query(default=20, ge=1, le=200),
    min_edge: float = Query(default=0.03, ge=0.0, le=1.0),
    settings_path: str | None = Query(default=None, alias="db_path"),
) -> list[dict[str, Any]]:
    """Value signals: model edge over market-implied probability above ``min_edge``."""
    settings = Settings(db_path=settings_path) if settings_path else Settings()
    repo = _repo(settings)
    limit = max(1, min(int(limit), 200))
    min_edge = float(min_edge)
    with repo.connection(ensure_schema=False, read_only=True) as conn:
        rows = conn.execute(
            """
            SELECT p.prediction_id, p.event_uid, p.market, p.line, p.outcome,
                   p.model_prob, p.raw_model_prob, p.market_prob, p.market_coverage,
                   p.market_observed_at, p.odds_decimal, p.clv, p.observed_at
            FROM predictions p
            WHERE p.odds_decimal IS NOT NULL
              AND p.model_prob > 0
            ORDER BY p.observed_at DESC, p.model_prob DESC
            LIMIT 2000
            """
        ).fetchall()
    now = datetime.now(UTC)
    from betdash.analytics.edge import model_edge

    def observed_dt(row: Any) -> Any:
        raw = row["market_observed_at"] or row["observed_at"]
        try:
            return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            return None

    seen: set[tuple] = set()
    out: list[dict[str, Any]] = []
    for r in rows:
        key = (r["event_uid"], r["market"], r["line"], r["outcome"])
        if key in seen:
            continue
        seen.add(key)
        odds = float(r["odds_decimal"])
        if odds <= 1.0:
            continue
        implied = 1.0 / odds
        raw_prob = r["raw_model_prob"]
        model_p = float(r["model_prob"])
        if raw_prob is not None and r["market_prob"] is not None:
            result = model_edge(
                float(raw_prob),
                implied,
                float(r["market_prob"]),
                int(r["market_coverage"] or 0),
                observed_dt(r),
                now=now,
            )
            edge = result.model_edge
            if result.status != "ok" or edge is None:
                continue
            status, market_prob, coverage, freshness = (
                result.status,
                result.market_prob,
                result.coverage,
                result.freshness_sec,
            )
            display_model = float(raw_prob)
        else:
            edge = model_p - implied
            status, market_prob, coverage, freshness = "legacy_implied", implied, None, None
            display_model = model_p
        if edge >= min_edge:
            out.append(
                {
                    "prediction_id": r["prediction_id"],
                    "event": r["event_uid"],
                    "market": r["market"],
                    "line": r["line"],
                    "outcome": r["outcome"],
                    "model_p": round(display_model, 4),
                    "market_implied": round(implied, 4),
                    "edge_pct": round(edge * 100, 2),
                    "odds": odds,
                    "clv": r["clv"],
                    "edge_status": status,
                    "model_prob": display_model,
                    "market_prob": market_prob,
                    "market_coverage": coverage,
                    "freshness_sec": freshness,
                }
            )
        if len(out) >= limit:
            break
    return out


@app.get("/runs")
def runs(
    limit: int = Query(default=10, ge=1, le=100),
    settings_path: str | None = Query(default=None, alias="db_path"),
) -> list[dict[str, Any]]:
    """Recent model runs with decoded metrics (OOF, edge_verdict, calibration, backend selection)."""
    settings = Settings(db_path=settings_path) if settings_path else Settings()
    repo = _repo(settings)
    runs = repo.model_runs(limit=limit)
    out: list[dict[str, Any]] = []
    for run in runs:
        metrics = run.get("metrics") or {}
        out.append(
            {
                "run_id": run.get("run_id"),
                "created_at": run.get("created_at"),
                "model_backend": metrics.get("model_backend"),
                "model_type": metrics.get("model_type"),
                "samples": metrics.get("samples"),
                "oof_brier": metrics.get("oof_brier"),
                "oof_log_loss": metrics.get("oof_log_loss"),
                "oof_hit_rate": metrics.get("oof_hit_rate"),
                "oof_samples": metrics.get("oof_samples"),
                "holdout_log_loss": metrics.get("holdout_log_loss"),
                "holdout_brier": metrics.get("holdout_brier"),
                "holdout_n": (metrics.get("holdout") or {}).get("n"),
                "edge_verdict": metrics.get("edge_verdict"),
                "backend_selection": metrics.get("backend_selection"),
                "backend_tuning": metrics.get("backend_tuning"),
                "calibration_guard": metrics.get("calibration_guard"),
            }
        )
    return out


@app.get("/betting-training")
def betting_training(
    holdout_days: int = Query(default=60, ge=7, le=365),
    settings_path: str | None = Query(default=None, alias="db_path"),
) -> dict[str, Any]:
    """Research-only matched-subset GO/NO_GO betting-training report."""
    settings = Settings(db_path=settings_path) if settings_path else Settings()
    from betdash.analytics.betting_training import matched_subset_report

    return matched_subset_report(_repo(settings), holdout_days=holdout_days)


@app.get("/metrics")
def metrics(
    settings_path: str | None = Query(default=None, alias="db_path"),
) -> dict[str, Any]:
    """Latest model run's full metrics dict (model transparency / OOF report).

    Returns the most recent model_run's ``metrics_json``, which contains
    out-of-fold metrics, edge verdict, calibration breakpoints, backend
    selection/tuning, holdout evaluation, and settlement feedback.
    """
    settings = Settings(db_path=settings_path) if settings_path else Settings()
    repo = _repo(settings)
    runs = repo.model_runs(limit=1)
    if not runs:
        return {"run_id": None, "created_at": None, "metrics": {}}
    return {
        "run_id": runs[0].get("run_id"),
        "created_at": runs[0].get("created_at"),
        "metrics": runs[0].get("metrics") or {},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="BetDash read-only research API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db-path", default=None, help="Path to SQLite database")
    args = parser.parse_args()
    import uvicorn

    if args.db_path:
        import os

        os.environ["DB_PATH"] = args.db_path
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
