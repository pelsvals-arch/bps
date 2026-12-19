"""Probability metrics and paired date-cluster bootstrap comparisons."""
from __future__ import annotations

import math
import random
from collections import defaultdict

from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score

from .walkforward import Prediction

EPS = 1e-12


def _log_loss(y: int, p: float) -> float:
    p = min(1 - EPS, max(EPS, p))
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def _calibration(y: list[int], p: list[float]) -> dict:
    if len(y) < 10 or len(set(y)) < 2:
        return {"intercept": None, "slope": None}
    logits = [
        [math.log(max(EPS, min(1 - EPS, value)) / (1 - max(EPS, min(1 - EPS, value))))]
        for value in p
    ]
    model = LogisticRegression(C=1e6, solver="lbfgs", max_iter=1000).fit(logits, y)
    return {
        "intercept": float(model.intercept_[0]),
        "slope": float(model.coef_[0][0]),
    }


def metrics(rows: list[Prediction], field: str) -> dict:
    if not rows:
        return {
            "n": 0,
            "log_loss": None,
            "brier": None,
            "auc": None,
            "accuracy": None,
            "calibration": {"intercept": None, "slope": None},
            "ece": None,
            "reliability": [],
        }
    y = [row.actual for row in rows]
    p = [min(1 - EPS, max(EPS, float(getattr(row, field)))) for row in rows]
    reliability = []
    ece = 0.0
    for bin_index in range(10):
        members = [
            (actual, probability)
            for actual, probability in zip(y, p, strict=True)
            if bin_index / 10 <= probability < (bin_index + 1) / 10
            or (bin_index == 9 and probability == 1)
        ]
        if members:
            mean_probability = sum(value for _, value in members) / len(members)
            observed_rate = sum(actual for actual, _ in members) / len(members)
            ece += len(members) / len(rows) * abs(mean_probability - observed_rate)
            reliability.append(
                {
                    "bin": bin_index,
                    "n": len(members),
                    "mean_p": mean_probability,
                    "observed": observed_rate,
                }
            )
    return {
        "n": len(rows),
        "log_loss": sum(
            _log_loss(actual, probability)
            for actual, probability in zip(y, p, strict=True)
        ) / len(rows),
        "brier": sum(
            (actual - probability) ** 2
            for actual, probability in zip(y, p, strict=True)
        ) / len(rows),
        "auc": float(roc_auc_score(y, p)) if len(set(y)) == 2 else None,
        "accuracy": sum(
            int((probability >= 0.5) == bool(actual))
            for actual, probability in zip(y, p, strict=True)
        ) / len(rows),
        "calibration": _calibration(y, p),
        "ece": ece,
        "reliability": reliability,
    }


def paired_date_bootstrap(
    rows: list[Prediction],
    candidate: str,
    baseline: str,
    seed: int = 17,
    samples: int = 1000,
) -> dict:
    groups = defaultdict(list)
    for row in rows:
        groups[row.match_date].append(row)
    dates = sorted(groups)
    if len(dates) < 5 or samples < 1:
        return {
            "n_dates": len(dates),
            "mean_delta_log_loss": None,
            "ci95": None,
        }
    rng = random.Random(seed)
    point = sum(
        _log_loss(row.actual, getattr(row, candidate))
        - _log_loss(row.actual, getattr(row, baseline))
        for row in rows
    ) / len(rows)
    deltas = []
    for _ in range(samples):
        selected = [rng.choice(dates) for _ in dates]
        sampled = [row for day in selected for row in groups[day]]
        delta = sum(
            _log_loss(row.actual, getattr(row, candidate))
            - _log_loss(row.actual, getattr(row, baseline))
            for row in sampled
        ) / len(sampled)
        deltas.append(delta)
    deltas.sort()
    return {
        "n_dates": len(dates),
        "mean_delta_log_loss": point,
        "ci95": [
            deltas[int(0.025 * (samples - 1))],
            deltas[int(0.975 * (samples - 1))],
        ],
        "interpretation": "negative favours candidate",
    }


def _segment_metrics(rows: list[Prediction], field: str) -> dict:
    groups = defaultdict(list)
    for row in rows:
        groups[str(getattr(row, field))].append(row)
    return {
        key: metrics(group, "p_logistic")
        for key, group in sorted(groups.items())
    }


def evaluate(
    rows: list[Prediction],
    seed: int = 17,
    bootstrap_samples: int = 1000,
) -> dict:
    result = {
        name: metrics(rows, name)
        for name in ("p_elo", "p_surface_elo", "p_logistic")
    }
    if rows and all(row.p_logistic_raw is not None for row in rows):
        result["p_logistic_raw"] = metrics(rows, "p_logistic_raw")
    result["calibration_methods"] = dict(
        __import__("collections").Counter(row.calibration_method for row in rows)
    )
    matched = [row for row in rows if row.p_market is not None]
    result["market_matched_n"] = len(matched)
    result["market"] = metrics(matched, "p_market")
    result["logistic_minus_elo"] = paired_date_bootstrap(
        rows, "p_logistic", "p_elo", seed, bootstrap_samples
    )
    result["logistic_minus_surface_elo"] = paired_date_bootstrap(
        rows, "p_logistic", "p_surface_elo", seed + 1, bootstrap_samples
    )
    result["logistic_minus_market"] = paired_date_bootstrap(
        matched, "p_logistic", "p_market", seed + 2, bootstrap_samples
    )
    result["by_tour"] = _segment_metrics(rows, "tour")
    result["by_surface"] = _segment_metrics(rows, "surface")
    result["n"] = len(rows)
    return result
