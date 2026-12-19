"""Expanding chronological folds and a final untouched holdout."""
from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import asdict, dataclass
from datetime import timedelta

from sklearn.feature_extraction import DictVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .types import FeatureRow


@dataclass(frozen=True, slots=True)
class Prediction:
    match_id: str
    match_date: str
    tour: str
    surface: str
    actual: int
    p_elo: float
    p_surface_elo: float
    p_logistic: float
    p_market: float | None
    fold: int
    split: str


@dataclass(frozen=True, slots=True)
class Fold:
    fold: int
    train_rows: int
    test_rows: int
    train_end: str
    test_start: str
    test_end_exclusive: str


def _elo_probability(diff: float) -> float:
    return 1.0 / (1.0 + math.exp(max(-20.0, min(20.0, -diff / 400 * math.log(10)))))


def _predict(train: list[FeatureRow], test: list[FeatureRow], c: float, seed: int,
             fold: int, split: str) -> list[Prediction]:
    model = make_pipeline(
        DictVectorizer(sparse=True),
        StandardScaler(with_mean=False),
        LogisticRegression(C=c, solver="liblinear", max_iter=2000, random_state=seed),
    )
    model.fit([r.x for r in train], [r.y for r in train])
    probs = model.predict_proba([r.x for r in test])[:, 1]
    result = []
    for row, p in zip(test, probs, strict=True):
        result.append(Prediction(
            match_id=row.match.match_id, match_date=row.match.day.isoformat(),
            tour=row.match.tour, surface=row.match.surface, actual=row.y,
            p_elo=_elo_probability(float(row.x["elo_diff"])),
            p_surface_elo=_elo_probability(float(row.x["surface_elo_diff"])),
            p_logistic=float(p), p_market=row.match.market_p1, fold=fold, split=split,
        ))
    return result


def walk_forward(features: list[FeatureRow], *, min_train: int = 250, test_days: int = 90,
                 holdout_days: int = 180, embargo_days: int = 0, c: float = 0.1,
                 seed: int = 17):
    if min_train < 2 or test_days < 1 or holdout_days < 1 or embargo_days < 0 or c <= 0:
        raise ValueError("invalid walk-forward settings")
    rows = sorted(features, key=lambda r: (r.match.day, r.match.match_id))
    if not rows:
        return [], [], [], {"status": "empty_dataset"}
    dates = sorted({r.match.day for r in rows})
    holdout_start = dates[-1] - timedelta(days=holdout_days - 1)
    holdout = [r for r in rows if r.match.day >= holdout_start]
    holdout_train = [r for r in rows if r.match.day < holdout_start - timedelta(days=embargo_days)]
    holdout_predictions = []
    holdout_info = {"start": holdout_start.isoformat(), "rows": len(holdout),
                    "train_rows": len(holdout_train), "status": "insufficient_training_rows"}
    if len(holdout_train) >= min_train and len({r.y for r in holdout_train}) == 2:
        holdout_predictions = _predict(holdout_train, holdout, c, seed, 0, "final_holdout")
        holdout_info["status"] = "predicted"
        holdout_info["train_end"] = max(r.match.day for r in holdout_train).isoformat()

    oof, folds, skipped = [], [], []
    index = fold_no = 0
    while index < len(dates) and dates[index] < holdout_start:
        start = dates[index]
        train_cutoff = start - timedelta(days=embargo_days)
        train = [r for r in rows if r.match.day < train_cutoff]
        if len(train) < min_train:
            index += 1
            continue
        end = min(start + timedelta(days=test_days), holdout_start)
        test = [r for r in rows if start <= r.match.day < end]
        index = bisect_left(dates, end)
        if not test:
            continue
        if len({r.y for r in train}) < 2:
            skipped.append({"test_start": start.isoformat(), "reason": "single_class_train"})
            continue
        fold_no += 1
        oof.extend(_predict(train, test, c, seed, fold_no, "oof"))
        folds.append(Fold(fold_no, len(train), len(test), max(r.match.day for r in train).isoformat(),
                          start.isoformat(), end.isoformat()))
    return oof, holdout_predictions, folds, {"holdout": holdout_info, "skipped": skipped}
