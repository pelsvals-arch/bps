import pytest

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.trainer import Trainer

_ROWS = [
    {"features": {"elo_p1": 0.1}, "actual": 0, "market": "match_winner"},
    {"features": {"elo_p1": 0.9}, "actual": 1, "market": "match_winner"},
]


def test_heavy_maintenance_records_clear_calibration_method(monkeypatch, tmp_path):
    trainer = Trainer(
        Repository(str(tmp_path / "cal.sqlite")),
        Settings(model_backend="logreg"),
        heavy_work=True,
    )
    monkeypatch.setattr(
        "betdash.models.trainer.compare_calibration_methods",
        lambda pairs, min_samples=100: {
            "n": len(pairs),
            "best": "platt",
            "clear": True,
            "reason": "clear winner",
            "folds": [{}],
            "fold_wins": {"platt": 2},
            "methods": {},
        },
    )
    oof = [(0.4, 0, dict(_ROWS[0])), (0.7, 1, dict(_ROWS[1]))]

    metrics = trainer._build_metrics(
        [dict(row) for row in _ROWS], [], {"folds": []}, oof_rows=oof
    )

    assert metrics["calibration_methods"]["match_winner"] == "platt"
    assert metrics["calibration_selection"]["match_winner"]["clear"] is True


def test_hot_trainer_skips_calibration_method_comparison(monkeypatch, tmp_path):
    trainer = Trainer(
        Repository(str(tmp_path / "hot.sqlite")),
        Settings(model_backend="logreg"),
        heavy_work=False,
    )
    monkeypatch.setattr(
        "betdash.models.trainer.compare_calibration_methods",
        lambda *args, **kwargs: pytest.fail("hot path must not compare calibration methods"),
    )
    oof = [(0.4, 0, dict(_ROWS[0])), (0.7, 1, dict(_ROWS[1]))]

    metrics = trainer._build_metrics(
        [dict(row) for row in _ROWS], [], {"folds": []}, oof_rows=oof
    )

    assert metrics["calibration_methods"] == {}
    assert metrics["calibration_selection"] == {}
