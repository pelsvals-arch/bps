"""Probability metrics and paired date-cluster bootstrap comparisons."""
from __future__ import annotations

import math
import random
from collections import defaultdict

from sklearn.metrics import roc_auc_score
from sklearn.linear_model import LogisticRegression

from .walkforward import Prediction


EPS = 1e-12


def _log_loss(y: int, p: float) -> float:
    p = min(1 - EPS, max(EPS, p))
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def _calibration(y: list[int], p: list[float]) -> dict:
    if len(y) < 10 or len(set(y)) < 2:
        return {"intercept": None, "slope": None}
    logits = [[math.log(max(EPS, min(1-EPS, v)) / (1-max(EPS, min(1-EPS, v))))] for v in p]
    model = LogisticRegression(C=1e6, solver="lbfgs", max_iter=1000).fit(logits, y)
    return {"intercept": float(model.intercept_[0]), "slope": float(model.coef_[0][0])}


def metrics(rows: list[Prediction], field: str) -> dict:
    if not rows:
        return {"n": 0, "log_loss": None, "brier": None, "auc": None, "accuracy": None,
                "calibration": {"intercept": None, "slope": None}, "ece": None, "reliability": []}
    y = [r.actual for r in rows]
    p = [min(1-EPS, max(EPS, float(getattr(r, field)))) for r in rows]
    reliability, ece = [], 0.0
    for i in range(10):
        members = [(a, b) for a, b in zip(y, p, strict=True) if i/10 <= b < (i+1)/10 or (i == 9 and b == 1)]
        if members:
            mean_p = sum(b for _, b in members) / len(members)
            rate = sum(a for a, _ in members) / len(members)
            ece += len(members)/len(rows) * abs(mean_p-rate)
            reliability.append({"bin": i, "n": len(members), "mean_p": mean_p, "observed": rate})
    return {
        "n": len(rows),
        "log_loss": sum(_log_loss(a, b) for a, b in zip(y, p, strict=True))/len(rows),
        "brier": sum((a-b)**2 for a, b in zip(y, p, strict=True))/len(rows),
        "auc": float(roc_auc_score(y, p)) if len(set(y)) == 2 else None,
        "accuracy": sum(int((b >= .5) == bool(a)) for a, b in zip(y, p, strict=True))/len(rows),
        "calibration": _calibration(y, p), "ece": ece, "reliability": reliability,
    }


def paired_date_bootstrap(rows: list[Prediction], candidate: str, baseline: str,
                          seed: int = 17, samples: int = 1000) -> dict:
    groups = defaultdict(list)
    for row in rows:
        groups[row.match_date].append(row)
    dates = sorted(groups)
    if len(dates) < 5 or samples < 1:
        return {"n_dates": len(dates), "mean_delta_log_loss": None, "ci95": None}
    rng = random.Random(seed)
    point = sum(_log_loss(r.actual, getattr(r, candidate)) - _log_loss(r.actual, getattr(r, baseline))
                for r in rows)/len(rows)
    deltas = []
    for _ in range(samples):
        selected = [rng.choice(dates) for _ in dates]
        sampled = [r for d in selected for r in groups[d]]
        deltas.append(sum(_log_loss(r.actual, getattr(r, candidate)) -
                          _log_loss(r.actual, getattr(r, baseline)) for r in sampled)/len(sampled))
    deltas.sort()
    return {"n_dates": len(dates), "mean_delta_log_loss": point,
            "ci95": [deltas[int(.025*(samples-1))], deltas[int(.975*(samples-1))]],
            "interpretation": "negative favours candidate"}


def evaluate(rows: list[Prediction], seed: int = 17, bootstrap_samples: int = 1000) -> dict:
    result = {name: metrics(rows, name) for name in ("p_elo", "p_surface_elo", "p_logistic")}
    matched = [r for r in rows if r.p_market is not None]
    result["market_matched_n"] = len(matched)
    result["market"] = metrics(matched, "p_market")
    result["logistic_minus_elo"] = paired_date_bootstrap(rows, "p_logistic", "p_elo", seed, bootstrap_samples)
    result["logistic_minus_market"] = paired_date_bootstrap(matched, "p_logistic", "p_market", seed+1, bootstrap_samples)
    result["n"] = len(rows)
    return result
