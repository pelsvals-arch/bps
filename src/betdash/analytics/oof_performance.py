"""Honest out-of-fold performance and chronological calibration holdout."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from betdash.analytics.calibration import (
    apply_blend,
    calibration_report,
    fit_blend_alpha,
    fit_isotonic,
    predict_isotonic,
)

Row = dict[str, Any]


def _time_key(row: Row) -> str:
    value = row.get("observed_at")
    if value is None:
        return ""
    return str(value.isoformat()) if hasattr(value, "isoformat") else str(value)


def _clean_rows(rows: Sequence[Row]) -> list[Row]:
    clean: list[Row] = []
    for row in rows:
        try:
            model_p = float(row["model_prob"])
            market_p = float(row["market_prob"])
            actual = int(row["actual"])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(model_p) or not math.isfinite(market_p) or actual not in (0, 1):
            continue
        # A missing market prior used to be stored as 0.0. Scoring it as a real
        # 0% market produces enormous market log loss and a fake model edge, so
        # only genuine probabilities participate.
        if not 0.0 < market_p < 1.0:
            continue
        clean.append(row)
    return clean


def split_oof_holdout(
    rows: Sequence[Row], holdout_frac: float = 0.2
) -> tuple[list[Row], list[Row]]:
    """Split already out-of-fold rows chronologically, preserving dict identity."""
    ordered = sorted(rows, key=_time_key)
    if len(ordered) < 2:
        return list(ordered), []
    count = int(len(ordered) * min(max(float(holdout_frac), 0.0), 1.0))
    count = max(1, min(count, len(ordered) - 1))
    return ordered[:-count], ordered[-count:]


def oof_performance_report(
    rows: Sequence[Row],
    data_version: str | None = None,
    model_version: str | None = None,
) -> dict[str, Any]:
    """Report OOF model quality, ROI, CLV and drawdown with denominators."""
    clean = _clean_rows(rows)
    pairs = [(float(r["model_prob"]), int(r["actual"])) for r in clean]
    market_pairs = [(float(r["market_prob"]), int(r["actual"])) for r in clean]
    model_scores = calibration_report(pairs)
    market_scores = calibration_report(market_pairs)
    model_ll_value = (
        float(model_scores["log_loss"]) if model_scores["log_loss"] is not None else None
    )
    market_ll_value = (
        float(market_scores["log_loss"]) if market_scores["log_loss"] is not None else None
    )
    delta = (
        None
        if model_ll_value is None or market_ll_value is None
        else market_ll_value - model_ll_value
    )

    pnls: list[float] = []
    clvs: list[float] = []
    for row in clean:
        try:
            coverage = int(row.get("coverage") or 0)
        except (TypeError, ValueError):
            coverage = 0
        if coverage < 2:
            continue
        odds_value = row.get("odds")
        odds = float(odds_value) if odds_value is not None else 0.0
        if odds > 1.0:
            actual = int(row["actual"])
            pnls.append(odds - 1.0 if actual == 1 else -1.0)
        clv = row.get("clv")
        if clv is not None:
            try:
                value = float(clv)
            except (TypeError, ValueError):
                value = None
            if value is not None and math.isfinite(value):
                clvs.append(value)

    equity = 0.0
    peak = 0.0
    max_drawdown = 0.0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)

    return {
        "denominator": len(clean),
        "brier": model_scores["brier"],
        "log_loss": model_ll_value,
        "ece": model_scores.get("ece"),
        "market_brier": market_scores["brier"],
        "market_log_loss": market_ll_value,
        "market_ece": market_scores.get("ece"),
        "delta_log_loss": delta,
        "roi": (sum(pnls) / len(pnls)) if pnls else None,
        "roi_denominator": len(pnls),
        "clv": (sum(clvs) / len(clvs)) if clvs else None,
        "clv_denominator": len(clvs),
        "max_drawdown": max_drawdown if pnls else None,
        "data_version": data_version,
        "model_version": model_version,
    }


def calibration_holdout_metrics(rows: Sequence[Row], holdout_frac: float = 0.2) -> dict[str, Any]:
    """Fit alpha/isotonic on the early OOF rows and evaluate on later rows."""
    train, holdout = split_oof_holdout(_clean_rows(rows), holdout_frac)
    if not train or not holdout:
        return {
            "holdout_denominator": 0,
            "holdout_log_loss": None,
            "holdout_brier": None,
            "holdout_blend_log_loss": None,
        }
    alpha = fit_blend_alpha(
        [(float(r["model_prob"]), float(r["market_prob"]), int(r["actual"])) for r in train]
    )
    breaks = fit_isotonic([(float(r["model_prob"]), int(r["actual"])) for r in train])
    calibrated = [
        (float(predict_isotonic(breaks, [float(r["model_prob"])])[0]), int(r["actual"]))
        for r in holdout
    ]
    blended = [
        (
            apply_blend(float(r["model_prob"]), float(r["market_prob"]), alpha),
            int(r["actual"]),
        )
        for r in holdout
    ]
    raw_report = calibration_report(calibrated)
    blend_report = calibration_report(blended)
    return {
        "holdout_denominator": len(holdout),
        "holdout_log_loss": raw_report["log_loss"],
        "holdout_brier": raw_report["brier"],
        "holdout_ece": raw_report.get("ece"),
        "holdout_blend_log_loss": blend_report["log_loss"],
        "holdout_blend_ece": blend_report.get("ece"),
    }
