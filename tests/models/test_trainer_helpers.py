from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from betdash.models.trainer_helpers import (
    _numeric_features,
    real_market_blend_pairs,
    stake_probability,
    walk_forward_windows,
)

BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _row_time(row: dict) -> datetime:
    return BASE_TIME + timedelta(days=int(row["day"]))


def test_numeric_features_skips_flags_nulls_and_unparseable_values():
    features = {"flag": True, "missing": None, "ratio": "1.5", "label": "hard", "count": 2}

    assert _numeric_features(features) == {"ratio": 1.5, "count": 2.0}


def test_real_market_blend_pairs_skips_unparseable_market_values():
    rows = [
        (0.6, 1, {"market_p1": "oops"}),
        (0.6, 1, {"market_p1": 0.4}),
    ]

    assert real_market_blend_pairs(rows) == [(0.6, 0.4, 1)]


def test_stake_probability_rejects_invalid_and_non_finite_values():
    assert stake_probability("nope") == 0.0
    assert stake_probability(float("inf")) == 0.0
    assert stake_probability(0.7) == pytest.approx(0.7)


def test_walk_forward_windows_requires_positive_window():
    rows = [{"day": 0}, {"day": 1}]

    assert list(walk_forward_windows(rows, 0, timedelta(0), _row_time)) == []


def test_walk_forward_windows_applies_embargo_to_train_rows():
    rows = [{"day": day} for day in range(4)]

    windows = list(walk_forward_windows(rows, 2, timedelta(days=1), _row_time))

    assert [(len(train), len(test)) for train, test in windows] == [(1, 2), (3, 1)]
    assert windows[1][0] == rows[:3]
    assert windows[1][1] == rows[3:]


def test_walk_forward_windows_skips_folds_below_min_train_rows():
    rows = [{"day": day} for day in range(30)]

    windows = list(
        walk_forward_windows(rows, 5, timedelta(0), _row_time, min_train_rows=20)
    )

    assert windows
    assert all(len(train) >= 20 for train, _test in windows)
    assert windows[0][1][0] == rows[21]


def test_walk_forward_windows_keeps_fold_at_min_train_rows_boundary():
    rows = [{"day": day} for day in range(25)]

    windows = list(
        walk_forward_windows(rows, 1, timedelta(0), _row_time, min_train_rows=20)
    )

    assert windows[0][1][0] == rows[20]
    assert len(windows[0][0]) == 20
