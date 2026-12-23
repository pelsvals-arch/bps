"""Honest time holdout, bootstrap confidence intervals and segment reports.

The holdout is the newest ``days`` of resolved rows. It exists for reporting
only: calibration and backend selection must be fitted on the pre-holdout
part returned by :func:`time_holdout`.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from betdash.analytics.calibration import calibration_report
from betdash.analytics.proper_scores import (
    brier_decomposition,
    calibration_slope_intercept,
    roc_auc,
)

Row = dict[str, Any]
Pair = tuple[float, int]


def to_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def row_time(row: Row) -> datetime:
    """Event start time when present, else the decision time."""
    return (
        to_datetime(row.get("event_start_at"))
        or to_datetime(row.get("observed_at"))
        or datetime.min.replace(tzinfo=timezone.utc)
    )


def time_holdout(
    rows: Sequence[Row],
    days: int = 60,
    *,
    now: datetime | None = None,
    time_key: Callable[[Row], datetime] = row_time,
) -> tuple[list[Row], list[Row]]:
    """Split rows into ``(pre_holdout, holdout)`` by the newest ``days``.

    Rows dated in the future relative to ``now`` are treated as training rows:
    a resolved row cannot legitimately be newer than the clock. When every row
    falls inside the window there is nothing left to fit on, so the split
    degrades to all-training instead of returning an empty training set.
    """
    ordered = sorted(rows, key=time_key)
    window = int(days)
    if not ordered or window <= 0:
        return ordered, []
    anchor = now or datetime.now(timezone.utc)
    cutoff = anchor - timedelta(days=window)
    train: list[Row] = []
    holdout: list[Row] = []
    for row in ordered:
        moment = time_key(row)
        if cutoff <= moment <= anchor:
            holdout.append(row)
        else:
            train.append(row)
    if not train:
        return ordered, []
    return train, holdout


def _valid_row(row: Row) -> tuple[float, float | None, int] | None:
    try:
        prob = float(row["model_prob"])
        actual = int(row["actual"])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(prob) or actual not in (0, 1):
        return None
    prob = min(max(prob, 1e-6), 1.0 - 1e-6)
    market: float | None
    try:
        market = float(row["market_prob"])
    except (KeyError, TypeError, ValueError):
        market = None
    if market is not None and (not math.isfinite(market) or not 0.0 < market < 1.0):
        market = None
    return prob, market, actual


def _row_market_logloss(p: float, actual: int) -> float:
    p = min(max(float(p), 1e-6), 1.0 - 1e-6)
    return -(actual * math.log(p) + (1 - actual) * math.log(1 - p))


def market_sanity(rows: Sequence[Row]) -> dict[str, Any]:
    """Diagnose suspicious market baseline (perspective/inversion/outliers)."""
    vals: list[tuple[float, int]] = []
    for row in rows:
        valid = _valid_row(row)
        if valid is None:
            continue
        _prob, market, actual = valid
        if market is None:
            continue
        vals.append((market, actual))
    if not vals:
        return {"n": 0, "suspicious": False}
    losses = [_row_market_logloss(m, a) for m, a in vals]
    inv_losses = [_row_market_logloss(1.0 - m, a) for m, a in vals]
    losses_sorted = sorted(losses)
    n = len(losses)

    def pct(p: float) -> float:
        idx = min(n - 1, max(0, int(round((p * (n - 1))))))
        return losses_sorted[idx]

    mean_ll = sum(losses) / n
    inv_mean_ll = sum(inv_losses) / n
    brier = sum((m - a) ** 2 for m, a in vals) / n
    inv_brier = sum(((1.0 - m) - a) ** 2 for m, a in vals) / n
    # perspective/inversion suspicion: inverted baseline materially better
    inversion_better = (inv_mean_ll + 0.05) < mean_ll
    outlier_p90 = pct(0.9)
    outlier_max = losses_sorted[-1]
    return {
        "n": n,
        "market_log_loss": mean_ll,
        "inverted_market_log_loss": inv_mean_ll,
        "market_brier": brier,
        "inverted_market_brier": inv_brier,
        "delta_log_loss_inverted_minus_market": inv_mean_ll - mean_ll,
        "inversion_suspected": inversion_better,
        "per_row_log_loss": {
            "median": pct(0.5),
            "p90": outlier_p90,
            "max": outlier_max,
            "mean": mean_ll,
        },
        "suspicious": bool(inversion_better or outlier_max > 2.5 or mean_ll > 1.2),
    }


def evaluate_holdout(rows: Sequence[Row]) -> dict[str, Any]:
    """Log-loss, Brier, accuracy, ECE and the delta against the market."""
    model_pairs: list[Pair] = []
    market_pairs: list[Pair] = []
    correct = 0
    for row in rows:
        valid = _valid_row(row)
        if valid is None:
            continue
        prob, market, actual = valid
        model_pairs.append((prob, actual))
        if market is not None:
            market_pairs.append((market, actual))
        correct += int((prob >= 0.5) == bool(actual))
    model = calibration_report(model_pairs)
    market = calibration_report(market_pairs)
    model_ll = model["log_loss"]
    market_ll = market["log_loss"]
    model_brier = model["brier"]
    market_brier = market["brier"]
    return {
        "n": len(model_pairs),
        "market_n": len(market_pairs),
        "accuracy": (correct / len(model_pairs)) if model_pairs else None,
        "log_loss": model_ll,
        "brier": model_brier,
        "ece": model.get("ece"),
        "market_log_loss": market_ll,
        "market_brier": market_brier,
        "market_ece": market.get("ece"),
        "delta_log_loss": (
            None if model_ll is None or market_ll is None else float(market_ll) - float(model_ll)
        ),
        "delta_brier": (
            None
            if model_brier is None or market_brier is None
            else float(market_brier) - float(model_brier)
        ),
        "auc": roc_auc(model_pairs),
        "market_auc": roc_auc(market_pairs),
        "brier_decomposition": brier_decomposition(model_pairs),
        "calibration": calibration_slope_intercept(model_pairs),
        "market_sanity": market_sanity(rows),
    }


def _percentile(values: Sequence[float], q: float) -> float:
    if not values:
        return math.nan
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = min(max(float(q), 0.0), 1.0) * (len(ordered) - 1)
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _losses(prob: float, market: float, actual: int) -> tuple[float, float, float, float]:
    model_ll = -(math.log(prob) if actual == 1 else math.log(1.0 - prob))
    market_ll = -(math.log(market) if actual == 1 else math.log(1.0 - market))
    return model_ll, market_ll, (prob - actual) ** 2, (market - actual) ** 2


def bootstrap_delta_ci(rows: Sequence[Row], n: int = 1000, seed: int = 7) -> dict[str, Any]:
    """Seeded percentile CI for ``market - model`` log-loss and Brier deltas.

    A positive delta means the model beats the market. ``favors_model`` is
    true only when the 95% interval lies strictly above zero.
    Resamples by event_uid when available to avoid overconfident CIs.
    """
    triples: list[tuple[float, float, int, str]] = []
    for row in rows:
        valid = _valid_row(row)
        if valid is None:
            continue
        prob, market, actual = valid
        if market is None:
            continue
        event_uid = str(row.get("event_uid") or "")
        triples.append((prob, market, actual, event_uid))
    resamples = max(1, int(n))
    empty = {
        "samples": len(triples),
        "resamples": resamples,
        "seed": int(seed),
        "delta_log_loss": {"mean": None, "lo": None, "hi": None},
        "delta_brier": {"mean": None, "lo": None, "hi": None},
        "excludes_zero": {"log_loss": False, "brier": False},
        "favors_model": {"log_loss": False, "brier": False},
    }
    if len(triples) < 2:
        return empty
    rng = random.Random(int(seed))
    log_loss_deltas: list[float] = []
    brier_deltas: list[float] = []
    clusters: dict[str, list[tuple[float, float, int]]] = {}
    for prob, market, actual, event_uid in triples:
        key = event_uid or f"__row__{len(clusters)}"
        clusters.setdefault(key, []).append((prob, market, actual))
    cluster_items = list(clusters.values())
    cluster_count = len(cluster_items)
    for _ in range(resamples):
        model_ll = market_ll = model_brier = market_brier = 0.0
        sample_count = 0
        for _ in range(cluster_count):
            cluster = cluster_items[rng.randrange(cluster_count)]
            for prob, market, actual in cluster:
                m_ll, k_ll, m_brier, k_brier = _losses(prob, market, actual)
                model_ll += m_ll
                market_ll += k_ll
                model_brier += m_brier
                market_brier += k_brier
                sample_count += 1
        if sample_count == 0:
            continue
        log_loss_deltas.append((market_ll - model_ll) / sample_count)
        brier_deltas.append((market_brier - model_brier) / sample_count)

    def _summary(values: Sequence[float]) -> dict[str, float]:
        return {
            "mean": sum(values) / len(values),
            "lo": _percentile(values, 0.025),
            "hi": _percentile(values, 0.975),
        }

    ll = _summary(log_loss_deltas)
    br = _summary(brier_deltas)
    return {
        "samples": len(triples),
        "resamples": resamples,
        "seed": int(seed),
        "delta_log_loss": ll,
        "delta_brier": br,
        "excludes_zero": {
            "log_loss": bool(ll["lo"] > 0 or ll["hi"] < 0),
            "brier": bool(br["lo"] > 0 or br["hi"] < 0),
        },
        "favors_model": {"log_loss": bool(ll["lo"] > 0), "brier": bool(br["lo"] > 0)},
    }


def _segment_summary(rows: Sequence[Row]) -> dict[str, Any]:
    report = evaluate_holdout(rows)
    return {
        key: report[key]
        for key in (
            "n",
            "accuracy",
            "log_loss",
            "brier",
            "market_log_loss",
            "delta_log_loss",
        )
    }


def _coverage(row: Row) -> int:
    try:
        return int(row.get("coverage") or 0)
    except (TypeError, ValueError):
        return 0


def _odds(row: Row) -> float | None:
    value = row.get("odds")
    if value is None:
        value = row.get("offered_odds")
    if value is None:
        return None
    try:
        odds = float(value)
    except (TypeError, ValueError):
        return None
    return odds if math.isfinite(odds) and odds > 1.0 else None


def _odds_bucket(odds: float) -> str:
    if odds <= 1.5:
        return "<=1.5"
    if odds <= 2.5:
        return "1.5-2.5"
    return ">2.5"


def segment_report(rows: Sequence[Row]) -> dict[str, dict[str, Any]]:
    """Quality slices: favorite/underdog, coverage, surface and odds buckets."""
    groups: dict[str, dict[str, list[Row]]] = {
        "market_side": {},
        "coverage": {},
        "surface": {},
        "odds": {},
    }
    for row in rows:
        valid = _valid_row(row)
        if valid is None:
            continue
        _prob, market, _actual = valid
        if market is not None:
            side = "favorite" if market >= 0.5 else "underdog"
            groups["market_side"].setdefault(side, []).append(row)
        coverage = _coverage(row)
        groups["coverage"].setdefault(">=2" if coverage >= 2 else "<2", []).append(row)
        surface = str(row.get("surface") or "unknown")
        groups["surface"].setdefault(surface, []).append(row)
        odds = _odds(row)
        if odds is not None:
            groups["odds"].setdefault(_odds_bucket(odds), []).append(row)
    return {
        dimension: {
            label: _segment_summary(segment)
            for label, segment in sorted(buckets.items())
            if segment
        }
        for dimension, buckets in groups.items()
    }
