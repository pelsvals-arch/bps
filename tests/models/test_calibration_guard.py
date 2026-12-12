from __future__ import annotations

from datetime import datetime, timedelta, timezone

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.trainer import Trainer, _calibration_guard

START = datetime(2026, 11, 1, tzinfo=timezone.utc)


def test_calibration_guard_drops_curve_that_hurts_log_loss() -> None:
    guard = _calibration_guard(0.0099, 401)

    assert guard["kept"] is False
    assert guard["reason"] == "calibration_worsens_holdout_log_loss"


def test_calibration_guard_keeps_curve_within_tolerance() -> None:
    assert _calibration_guard(0.0005, 401)["kept"] is True
    assert _calibration_guard(-0.01, 401)["kept"] is True


def test_calibration_guard_needs_enough_holdout_rows() -> None:
    guard = _calibration_guard(0.05, 10)

    assert guard["kept"] is True
    assert guard["reason"] == "insufficient_holdout"


def test_calibration_guard_handles_missing_holdout() -> None:
    guard = _calibration_guard(None, 0)

    assert guard["kept"] is True
    assert guard["delta_log_loss_vs_raw"] is None


def test_build_metrics_records_calibration_guard(tmp_path) -> None:
    trainer = Trainer(Repository(str(tmp_path / "guard.sqlite")), Settings())
    rows = [
        {
            "event_uid": f"g{i}",
            "event_start_at": (START + timedelta(hours=i)).isoformat(),
            "features": {"signal": float(actual)},
            "actual": actual,
            "market_p1": 0.2 if actual == 0 else 0.8,
            "market_coverage": 2,
            "offered_odds": 2.0,
        }
        for i, actual in enumerate([0, 1, 0, 1, 0, 1, 0, 1])
    ]

    metrics = trainer._build_metrics(rows, [], {"accuracy": None})

    assert metrics["calibration_guard"]["kept"] is True
    assert metrics["holdout_calibrated"] is not None
