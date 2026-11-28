"""Honest metrics from settled predictions already stored in the database."""

from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite
from typing import Any

from betdash.backtest.engine import BacktestReport, PredictionRecord
from betdash.backtest.metrics import all as metrics_all

_QUERY = """
SELECT po.prediction_id, po.event_uid, po.market, po.outcome, po.model_prob,
       po.odds_decimal, po.actual, po.clv,
       p.observed_at, COALESCE(p.event_start_at, c.start_at) AS event_start_at,
       c.league
FROM prediction_outcomes po
JOIN predictions p ON p.prediction_id = po.prediction_id
LEFT JOIN canonical_events c ON c.event_uid = po.event_uid
ORDER BY po.event_uid, po.prediction_id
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
    clv_sample_count = 0

    with repo.connection() as conn:
        rows = conn.execute(_QUERY).fetchall()

    for row in rows:
        odds = row["odds_decimal"]
        if odds is None or not isfinite(float(odds)):
            continue
        observed_at = _parse_dt(row["observed_at"])
        event_start_at = _parse_dt(row["event_start_at"])
        if observed_at is None or event_start_at is None:
            continue
        clv = row["clv"]
        if clv is not None and not isfinite(float(clv)):
            clv = None
        if clv is not None:
            clv_sample_count += 1
        records.append(
            PredictionRecord(
                event_uid=row["event_uid"],
                market=row["market"],
                outcome=row["outcome"],
                odds_decimal=float(odds),
                model_prob=float(row["model_prob"]),
                observed_at=observed_at,
                event_start_at=event_start_at,
                actual=int(row["actual"]),
                clv=None if clv is None else float(clv),
                league=row["league"] or "unknown",
            )
        )

    report = BacktestReport(
        predictions=records,
        clv_sample_count=clv_sample_count,
        signals=[],
    )
    summary = metrics_all(report)
    summary["report"] = report
    summary["settled_count"] = len(records)
    summary["source"] = "settled_predictions_not_oof"
    summary["note"] = (
        "Historical settled predictions, not an out-of-sample backtest; "
        "no betting recommendation."
    )
    return summary
