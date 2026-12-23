"""Expanding chronological folds and a final untouched holdout."""
from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import dataclass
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
    p_logistic_raw: float | None = None
    calibration_method: str = "none"


@dataclass(frozen=True, slots=True)
class Fold:
    fold: int
    train_rows: int
    test_rows: int
    train_end: str
    test_start: str
    test_end_exclusive: str


def _elo_probability(diff: float) -> float:
    return 1.0 / (
        1.0 + math.exp(max(-20.0, min(20.0, -diff / 400 * math.log(10))))
    )


def _logit(probability: float) -> float:
    bounded = min(1 - 1e-12, max(1e-12, probability))
    return math.log(bounded / (1 - bounded))


def _predict(
    train: list[FeatureRow],
    test: list[FeatureRow],
    c: float,
    seed: int,
    fold: int,
    split: str,
) -> list[Prediction]:
    train_dates = sorted({row.match.day for row in train})
    calibration_start = (
        train_dates[int(len(train_dates) * 0.8)]
        if len(train_dates) >= 5
        else None
    )
    if calibration_start is None:
        core_train = train
        calibration_rows: list[FeatureRow] = []
    else:
        core_train = [row for row in train if row.match.day < calibration_start]
        calibration_rows = [
            row for row in train if row.match.day >= calibration_start
        ]

    if len({row.y for row in core_train}) < 2:
        core_train = train
        calibration_rows = []

    model = make_pipeline(
        DictVectorizer(sparse=True),
        StandardScaler(with_mean=False),
        LogisticRegression(
            C=c,
            solver="lbfgs",
            max_iter=2000,
            random_state=seed,
        ),
    )
    model.fit([row.x for row in core_train], [row.y for row in core_train])

    calibration_method = "identity_fallback"
    calibrator = None
    if len(calibration_rows) >= 30 and len({row.y for row in calibration_rows}) == 2:
        calibration_raw = model.predict_proba(
            [row.x for row in calibration_rows]
        )[:, 1]
        calibration_logits = [[_logit(float(value))] for value in calibration_raw]
        calibrator = LogisticRegression(C=1e6, solver="lbfgs", max_iter=1000)
        calibrator.fit(calibration_logits, [row.y for row in calibration_rows])
        calibration_method = "platt_time_tail"

    raw_probabilities = model.predict_proba([row.x for row in test])[:, 1]
    result = []
    for row, raw_probability in zip(test, raw_probabilities, strict=True):
        raw_probability = float(raw_probability)
        if calibrator is None:
            calibrated_probability = raw_probability
        else:
            calibrated_probability = float(
                calibrator.predict_proba([[_logit(raw_probability)]])[0, 1]
            )
        result.append(
            Prediction(
                match_id=row.match.match_id,
                match_date=row.match.day.isoformat(),
                tour=row.match.tour,
                surface=row.match.surface,
                actual=row.y,
                p_elo=_elo_probability(float(row.x["elo_diff"])),
                p_surface_elo=_elo_probability(float(row.x["surface_elo_diff"])),
                p_logistic=calibrated_probability,
                p_market=row.match.market_p1,
                fold=fold,
                split=split,
                p_logistic_raw=raw_probability,
                calibration_method=calibration_method,
            )
        )
    return result


def walk_forward(
    features: list[FeatureRow],
    *,
    min_train: int = 250,
    test_days: int = 90,
    holdout_days: int = 180,
    embargo_days: int = 0,
    c: float = 0.1,
    seed: int = 17,
):
    if (
        min_train < 2
        or test_days < 1
        or holdout_days < 1
        or embargo_days < 0
        or not math.isfinite(c)
        or c <= 0
    ):
        raise ValueError("invalid walk-forward settings")
    rows = sorted(features, key=lambda row: (row.match.day, row.match.match_id))
    if not rows:
        return [], [], [], {"status": "empty_dataset"}

    dates = sorted({row.match.day for row in rows})
    holdout_start = dates[-1] - timedelta(days=holdout_days - 1)
    holdout = [row for row in rows if row.match.day >= holdout_start]
    holdout_train = [
        row
        for row in rows
        if row.match.day < holdout_start - timedelta(days=embargo_days)
    ]
    holdout_predictions = []
    holdout_info = {
        "start": holdout_start.isoformat(),
        "rows": len(holdout),
        "train_rows": len(holdout_train),
        "status": "insufficient_training_rows",
    }

    # Do not silently shrink a requested final holdout to fit a short dataset.
    # If the holdout begins on/before the first observed date, no independent
    # training history exists and all resulting metrics would be empty.
    if holdout_start <= dates[0]:
        holdout_info["status"] = "holdout_window_covers_entire_dataset"
        return [], [], [], {
            "status": "insufficient_dataset_span",
            "dataset": {
                "start": dates[0].isoformat(),
                "end": dates[-1].isoformat(),
                "unique_dates": len(dates),
            },
            "requested": {
                "min_train": min_train,
                "test_days": test_days,
                "holdout_days": holdout_days,
                "embargo_days": embargo_days,
            },
            "holdout": holdout_info,
            "skipped": [],
        }
    if len(holdout_train) >= min_train and len({row.y for row in holdout_train}) == 2:
        holdout_predictions = _predict(
            holdout_train, holdout, c, seed, 0, "final_holdout"
        )
        holdout_info["status"] = "predicted"
        holdout_info["train_end"] = max(
            row.match.day for row in holdout_train
        ).isoformat()

    oof = []
    folds = []
    skipped = []
    index = 0
    fold_no = 0
    while index < len(dates) and dates[index] < holdout_start:
        start = dates[index]
        train_cutoff = start - timedelta(days=embargo_days)
        train = [row for row in rows if row.match.day < train_cutoff]
        if len(train) < min_train:
            index += 1
            continue
        end = min(start + timedelta(days=test_days), holdout_start)
        test = [row for row in rows if start <= row.match.day < end]
        index = bisect_left(dates, end)
        if not test:
            continue
        if len({row.y for row in train}) < 2:
            skipped.append(
                {"test_start": start.isoformat(), "reason": "single_class_train"}
            )
            continue
        fold_no += 1
        oof.extend(_predict(train, test, c, seed, fold_no, "oof"))
        folds.append(
            Fold(
                fold_no,
                len(train),
                len(test),
                max(row.match.day for row in train).isoformat(),
                start.isoformat(),
                end.isoformat(),
            )
        )
    return (
        oof,
        holdout_predictions,
        folds,
        {"holdout": holdout_info, "skipped": skipped},
    )
