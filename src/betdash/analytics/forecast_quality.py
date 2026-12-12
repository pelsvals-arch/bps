"""Honest quality report for stored, settled predictions."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from betdash.analytics.calibration import calibration_report, market_comparison
from betdash.analytics.prediction_links import link_prediction_results
from betdash.analytics.prediction_outcomes import backfill_prediction_outcomes, prediction_outcomes


def _finite_odds(value: Any) -> float | None:
    try:
        odds = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(odds) or odds <= 1.0:
        return None
    return odds


def _market_pairs(rows: list[dict[str, Any]]) -> list[tuple[float, float, int]]:
    by_event: dict[tuple[str, str, Any], dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in rows:
        if row.get("outcome") in {"p1", "p2"}:
            key = (str(row.get("event_uid")), str(row.get("market")), row.get("line"))
            by_event[key][str(row["outcome"])] = row
    pairs: list[tuple[float, float, int]] = []
    for outcomes in by_event.values():
        if set(outcomes) != {"p1", "p2"}:
            continue
        raw_odds = {side: _finite_odds(outcomes[side].get("odds_decimal")) for side in ("p1", "p2")}
        if raw_odds["p1"] is None or raw_odds["p2"] is None:
            continue
        odds_p1 = float(raw_odds["p1"])
        odds_p2 = float(raw_odds["p2"])
        inverse = {"p1": 1.0 / odds_p1, "p2": 1.0 / odds_p2}
        total = inverse["p1"] + inverse["p2"]
        for side in ("p1", "p2"):
            row = outcomes[side]
            try:
                actual = int(row["actual"])
            except (KeyError, TypeError, ValueError):
                continue
            if actual not in (0, 1):
                continue
            pairs.append((float(row["model_prob"]), inverse[side] / total, actual))
    return pairs


def _event_year(row: dict[str, Any]) -> str:
    raw = str(row.get("event_start_at") or "").strip()
    year = raw[:4]
    if len(year) == 4 and year.isdigit():
        return year
    return "unknown"


def market_pairs_by_year(rows: list[dict[str, Any]]) -> dict[str, list[tuple[float, float, int]]]:
    """Group settled market pairs by the year the event started."""
    by_year: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_year[_event_year(row)].append(row)
    return {year: _market_pairs(group) for year, group in by_year.items()}


def forecast_quality_report(repo: Any) -> dict[str, Any]:
    """Link, settle, and score stored predictions without claiming OOF."""
    links = link_prediction_results(repo)
    settlement = backfill_prediction_outcomes(repo)
    rows = prediction_outcomes(repo)
    match_rows = [row for row in rows if str(row.get("market")) == "match_winner"]
    calibration = calibration_report([(row["model_prob"], row["actual"]) for row in match_rows])
    comparison = market_comparison(_market_pairs(match_rows))
    by_year = {
        year: market_comparison(pairs)
        for year, pairs in market_pairs_by_year(match_rows).items()
        if pairs
    }
    by_market: dict[str, dict[str, Any]] = {}
    for market in sorted({str(row.get("market")) for row in rows}):
        market_rows = [row for row in rows if str(row.get("market")) == market]
        market_calibration = calibration_report(
            [(row["model_prob"], row["actual"]) for row in market_rows]
        )
        by_market[market] = {
            "n": market_calibration["n"],
            "brier": market_calibration["brier"],
            "log_loss": market_calibration["log_loss"],
            "ece": market_calibration.get("ece"),
        }
    return {
        "links": links,
        "settlement": settlement,
        "n_settled": len(rows),
        "sample_type": "historical_settled_predictions_not_oof",
        "warning": (
            "Stored predictions are historical settled predictions, not out-of-sample; "
            "use walk-forward OOF pairs for model selection."
        ),
        "model": {
            "n": calibration["n"],
            "brier": calibration["brier"],
            "log_loss": calibration["log_loss"],
            "bins": calibration["bins"],
        },
        "market": comparison,
        "by_year": by_year,
        "by_market": by_market,
    }
