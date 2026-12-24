"""Honest quality report for stored, settled predictions."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from betdash.analytics.calibration import calibration_report, market_comparison
from betdash.analytics.prediction_links import link_prediction_results
from betdash.analytics.prediction_outcomes import backfill_prediction_outcomes, prediction_outcomes
from betdash.markets.de_vig import implied_probs, is_sane_book


def _finite_odds(value: Any) -> float | None:
    try:
        odds = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(odds) or odds <= 1.0:
        return None
    return odds


def _pairs_for_odds_field(
    rows: list[dict[str, Any]], odds_field: str, *, require_sane: bool = False
) -> list[tuple[float, float, int]]:
    by_event: dict[tuple[str, str, Any], dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in rows:
        if row.get("outcome") in {"p1", "p2"}:
            key = (str(row.get("event_uid")), str(row.get("market")), row.get("line"))
            by_event[key][str(row["outcome"])] = row
    pairs: list[tuple[float, float, int]] = []
    for outcomes in by_event.values():
        if set(outcomes) != {"p1", "p2"}:
            continue
        raw_odds = {side: _finite_odds(outcomes[side].get(odds_field)) for side in ("p1", "p2")}
        if raw_odds["p1"] is None or raw_odds["p2"] is None:
            continue
        odds_p1 = float(raw_odds["p1"])
        odds_p2 = float(raw_odds["p2"])
        if require_sane and not is_sane_book([odds_p1, odds_p2]):
            continue
        fair = implied_probs([odds_p1, odds_p2])
        for side, fair_prob in zip(
            ("p1", "p2"), fair, strict=False
        ):  # fair may be [] for invalid odds
            row = outcomes[side]
            try:
                actual = int(row["actual"])
            except (KeyError, TypeError, ValueError):
                continue
            if actual not in (0, 1):
                continue
            pairs.append((float(row["model_prob"]), float(fair_prob), actual))
    return pairs


def _market_pairs(rows: list[dict[str, Any]]) -> list[tuple[float, float, int]]:
    return _pairs_for_odds_field(rows, "odds_decimal")


def _closing_pairs(rows: list[dict[str, Any]]) -> list[tuple[float, float, int]]:
    """Model vs de-vigged closing line pairs (the honest closing benchmark)."""
    return _pairs_for_odds_field(rows, "closing_odds", require_sane=True)


def _coverage(repo: Any, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Per-market settlement and CLV coverage, not just scored samples."""
    with repo.connection() as connection:
        totals = connection.execute(
            "SELECT market, COUNT(*) AS n FROM predictions GROUP BY market"
        ).fetchall()
    settled_by_market: dict[str, int] = defaultdict(int)
    clvs_by_market: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        market = str(row.get("market") or "")
        settled_by_market[market] += 1
        raw_clv = row.get("clv")
        if raw_clv is None:
            continue
        try:
            clv = float(raw_clv)
        except (TypeError, ValueError):
            continue
        if math.isfinite(clv):
            clvs_by_market[market].append(clv)
    by_market: dict[str, dict[str, Any]] = {}
    for row in totals:
        market = str(row["market"])
        n_predictions = int(row["n"] or 0)
        n_settled = int(settled_by_market.get(market, 0))
        clvs = clvs_by_market.get(market, [])
        by_market[market] = {
            "n_predictions": n_predictions,
            "n_settled": n_settled,
            "settle_rate": (n_settled / n_predictions) if n_predictions else 0.0,
            "clv_n": len(clvs),
            "clv_avg": (sum(clvs) / len(clvs)) if clvs else None,
        }
    return {"by_market": by_market}


def _event_year(row: dict[str, Any]) -> str:
    raw = str(row.get("event_start_at") or "").strip()
    year = raw[:4]
    if len(year) == 4 and year.isdigit():
        return year
    return "unknown"


def _coverage_split(rows: list[dict[str, Any]]) -> dict[str, Any]:
    buckets: dict[str, list[float]] = {"coverage_ge_2": [], "coverage_lt_2": []}
    for row in rows:
        try:
            coverage = int(row.get("market_coverage") or 0)
        except (TypeError, ValueError):
            coverage = 0
        key = "coverage_ge_2" if coverage >= 2 else "coverage_lt_2"
        raw_clv = row.get("clv")
        if raw_clv is None:
            continue
        try:
            clv = float(raw_clv)
        except (TypeError, ValueError):
            continue
        if math.isfinite(clv):
            buckets[key].append(clv)
    out: dict[str, Any] = {}
    for key, clvs in buckets.items():
        out[key] = {
            "clv_n": len(clvs),
            "clv_avg": (sum(clvs) / len(clvs)) if clvs else None,
        }
    return out


def _is_neutral_fallback(row: dict[str, Any]) -> bool:
    """True for the old no-model fallback (constant 0.5, no market prior)."""
    raw_model = row.get("model_prob")
    if raw_model is None:
        return False
    try:
        model = float(raw_model)
    except (TypeError, ValueError):
        return False
    if abs(model - 0.5) > 1e-9:
        return False
    raw = row.get("raw_model_prob")
    if raw is not None:
        try:
            if abs(float(raw) - 0.5) > 1e-9:
                return False
        except (TypeError, ValueError):
            return False
    market = row.get("prediction_market_prob")
    if market is not None:
        return False
    coverage = row.get("market_coverage")
    try:
        if coverage is not None and int(coverage) > 0:
            return False
    except (TypeError, ValueError):
        return False
    return True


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
    neutral = [row for row in rows if _is_neutral_fallback(row)]
    scored_rows = [row for row in rows if not _is_neutral_fallback(row)]
    match_rows = [row for row in scored_rows if str(row.get("market")) == "match_winner"]
    calibration = calibration_report([(row["model_prob"], row["actual"]) for row in match_rows])
    comparison = market_comparison(_market_pairs(match_rows))
    closing = market_comparison(_closing_pairs(match_rows))
    closing["beats_closing_log_loss"] = (
        None
        if closing["n"] == 0 or closing["delta_log_loss"] is None
        else bool(closing["delta_log_loss"] > 0)
    )
    by_year = {
        year: market_comparison(pairs)
        for year, pairs in market_pairs_by_year(match_rows).items()
        if pairs
    }
    by_market: dict[str, dict[str, Any]] = {}
    for market in sorted({str(row.get("market")) for row in scored_rows}):
        market_rows = [row for row in scored_rows if str(row.get("market")) == market]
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
        "coverage": _coverage(repo, rows),
        "clv_by_coverage": _coverage_split(rows),
        "n_settled": len(rows),
        "n_neutral_fallback": len(neutral),
        "n_scored": len(scored_rows),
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
        "closing": closing,
        "by_year": by_year,
        "by_market": by_market,
    }
