"""Honest metrics from settled predictions already stored in the database."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from math import isfinite
from typing import Any

from betdash.backtest.engine import BacktestReport, PredictionRecord
from betdash.backtest.metrics import MIN_EDGE_SAMPLES
from betdash.backtest.metrics import all as metrics_all

_QUERY = """
SELECT po.prediction_id, po.event_uid, po.market, po.outcome, po.model_prob,
       po.odds_decimal, po.actual, po.clv,
       p.observed_at, po.settled_at, p.line,
       COALESCE(p.event_start_at, c.start_at) AS event_start_at,
       c.league
FROM prediction_outcomes po
JOIN predictions p ON p.prediction_id = po.prediction_id
LEFT JOIN canonical_events c ON c.event_uid = po.event_uid
ORDER BY po.event_uid, p.observed_at, po.settled_at, po.prediction_id
"""


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def settled_prediction_report(repo: Any) -> dict[str, Any]:
    """Build a BacktestReport from settled prediction_outcomes rows."""
    records: list[PredictionRecord] = []
    priced_records: list[PredictionRecord] = []
    clv_sample_count = 0

    with repo.connection() as conn:
        rows = conn.execute(_QUERY).fetchall()
        total_events = int(
            conn.execute("SELECT COUNT(DISTINCT event_uid) FROM predictions").fetchone()[0]
        )

    n_rows = len(rows)

    def _moment(value: Any) -> datetime:
        return _parse_dt(value) or datetime.min.replace(tzinfo=timezone.utc)

    def recency(row: Any) -> tuple[datetime, datetime, str]:
        return (
            _moment(row["observed_at"]),
            _moment(row["settled_at"]),
            str(row["prediction_id"]),
        )

    latest: dict[tuple[str, str, str, Any], Any] = {}
    for row in rows:
        key = (row["event_uid"], row["market"], row["outcome"], row["line"])
        previous = latest.get(key)
        if previous is None or recency(row) >= recency(previous):
            latest[key] = row

    for row in latest.values():
        observed_at = _parse_dt(row["observed_at"])
        event_start_at = _parse_dt(row["event_start_at"])
        if observed_at is None or event_start_at is None:
            continue
        clv = row["clv"]
        if clv is not None and not isfinite(float(clv)):
            clv = None
        if clv is not None:
            clv_sample_count += 1
        odds_raw = row["odds_decimal"]
        odds = float(odds_raw) if odds_raw is not None else None
        priced = odds is not None and isfinite(odds)
        odds_decimal = odds if priced else None
        record = PredictionRecord(
            event_uid=row["event_uid"],
            market=row["market"],
            outcome=row["outcome"],
            odds_decimal=odds_decimal,
            model_prob=float(row["model_prob"]),
            observed_at=observed_at,
            event_start_at=event_start_at,
            actual=int(row["actual"]),
            clv=None if clv is None else float(clv),
            league=row["league"] or "unknown",
        )
        records.append(record)
        if odds_decimal is not None:
            priced_records.append(record)

    report = BacktestReport(
        predictions=records,
        clv_sample_count=clv_sample_count,
        signals=[],
    )
    metric_records = [
        replace(record, odds_decimal=1.0 if record.odds_decimal is None else record.odds_decimal)
        for record in records
    ]
    summary = metrics_all(
        BacktestReport(
            predictions=metric_records,
            clv_sample_count=clv_sample_count,
            signals=[],
        )
    )
    priced_summary = metrics_all(
        BacktestReport(
            predictions=priced_records,
            clv_sample_count=clv_sample_count,
            signals=[],
        )
    )
    for key in ("roi", "max_drawdown", "profit_by_market", "profit_by_league"):
        summary[key] = priced_summary[key]
    if not priced_records:
        summary["roi"] = None
    edge_ok = len(priced_records) >= MIN_EDGE_SAMPLES
    summary["edge_report_allowed"] = edge_ok
    if edge_ok:
        summary.pop("edge_warning", None)
    else:
        summary["edge_warning"] = (
            f"minimum sample guard: need >= {MIN_EDGE_SAMPLES} priced settled rows"
        )
    summary["priced_count"] = len(priced_records)
    summary["report"] = report
    n_events = len({record.event_uid for record in records})
    summary["settled_count"] = len(records)
    summary["n_events"] = n_events
    summary["n_rows"] = n_rows
    summary["coverage_settled"] = n_events / total_events if total_events else 0.0
    summary["source"] = "settled_predictions_not_oof"
    summary["note"] = (
        "Historical settled predictions for all saved sides, not a strategy or "
        "an out-of-sample backtest; P&L uses only rows with decimal odds, "
        "accuracy metrics keep every settled row; no betting recommendation."
    )
    return summary
