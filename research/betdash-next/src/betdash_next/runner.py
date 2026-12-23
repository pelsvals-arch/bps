"""Reproducible experiment runner and manifest writer."""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from .evaluation import evaluate
from .ratings import build_features
from .types import load_csv
from .walkforward import walk_forward


def run(
    input_csv: str | Path,
    *,
    min_train: int = 250,
    test_days: int = 90,
    holdout_days: int = 180,
    embargo_days: int = 0,
    c: float = 0.1,
    seed: int = 17,
    bootstrap_samples: int = 1000,
):
    path = Path(input_csv)
    raw = path.read_bytes()
    matches = load_csv(path)
    features = build_features(matches)
    oof, holdout, folds, split_info = walk_forward(
        features,
        min_train=min_train,
        test_days=test_days,
        holdout_days=holdout_days,
        embargo_days=embargo_days,
        c=c,
        seed=seed,
    )
    report = {
        "schema_version": "1.0",
        "experiment": "prequential-elo-logistic-v1",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "dataset": {
            "file": path.name,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "matches": len(matches),
            "date_min": matches[0].day.isoformat() if matches else None,
            "date_max": matches[-1].day.isoformat() if matches else None,
            "target_counts": {
                "player_1_wins": sum(match.actual == 1 for match in matches),
                "player_2_wins": sum(match.actual == 0 for match in matches),
            },
        },
        "config": {
            "min_train": min_train,
            "test_days": test_days,
            "holdout_days": holdout_days,
            "embargo_days": embargo_days,
            "logistic_c": c,
            "seed": seed,
            "bootstrap_samples": bootstrap_samples,
        },
        "walk_forward": {
            "folds": [
                f.__dict__
                if hasattr(f, "__dict__")
                else {
                    "fold": f.fold,
                    "train_rows": f.train_rows,
                    "test_rows": f.test_rows,
                    "train_end": f.train_end,
                    "test_start": f.test_start,
                    "test_end_exclusive": f.test_end_exclusive,
                }
                for f in folds
            ],
            "oof_predictions": len(oof),
            "holdout_predictions": len(holdout),
            "split_info": split_info,
        },
        "oof_metrics": evaluate(oof, seed, bootstrap_samples),
        "holdout_metrics": evaluate(holdout, seed + 100, bootstrap_samples),
        "caveats": [
            "No claim of real-data improvement until an owner-provided historical snapshot is evaluated.",
            "Market comparisons use only rows with explicitly timestamped pre-match two-sided odds.",
        ],
    }
    predictions = oof + holdout
    return report, predictions


def write_report(path: str | Path, report: dict) -> None:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def write_predictions(path: str | Path, rows) -> None:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "match_id",
        "match_date",
        "tour",
        "surface",
        "actual",
        "p_elo",
        "p_surface_elo",
        "p_logistic",
        "p_logistic_raw",
        "calibration_method",
        "p_market",
        "fold",
        "split",
    ]
    with out.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: getattr(row, key) for key in fields})
