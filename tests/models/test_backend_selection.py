import pytest

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.trainer import Trainer

_ROWS = [
    {"features": {"elo_p1": 0.1}, "actual": 0},
    {"features": {"elo_p1": 0.9}, "actual": 1},
    {"features": {"elo_p1": 0.2}, "actual": 0},
    {"features": {"elo_p1": 0.8}, "actual": 1},
]


def test_trainer_uses_configured_hist_gb_backend(tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "hist.sqlite")), Settings(model_backend="hist_gb"))

    fitted = trainer._fit_model([dict(row) for row in _ROWS])

    assert fitted["type"] == "hist_gb"


def test_trainer_records_backend_comparison(tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "cmp.sqlite")), Settings(model_backend="auto"))
    rows = [dict(row) for row in _ROWS]

    trainer._fit_model(rows)
    metrics = trainer._build_metrics(rows, rows, {"folds": []}, oof_rows=[])

    assert "logreg" in metrics["backend_comparison"]


def test_auto_backend_ignores_booster_below_minimum_samples(monkeypatch, tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "min.sqlite")), Settings(model_backend="auto"))
    rows = [
        {"features": {"elo_p1": 0.1 if i % 2 == 0 else 0.9}, "actual": i % 2} for i in range(10)
    ]
    monkeypatch.setattr(
        "betdash.models.trainer.collect_backend_oof",
        lambda rows, names, window=5, embargo=None: {
            "lightgbm": [(0.9, 1, {})] * 10,
            "hist_gb": [(0.6, 1, {})] * 15 + [(0.4, 0, {})] * 15,
            "logreg": [(0.55, 1, {})] * 15 + [(0.45, 0, {})] * 15,
        },
    )
    monkeypatch.setattr(
        "betdash.models.trainer.compare_backends_by_simulation",
        lambda oof, **kwargs: {},
    )

    fitted = trainer._fit_model(rows)

    assert fitted["type"] in {"logreg", "hist_gb"}


def test_auto_backend_selects_best_log_loss(monkeypatch, tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "tie.sqlite")), Settings(model_backend="auto"))
    rows = [dict(row) for row in _ROWS]
    monkeypatch.setattr(
        "betdash.models.trainer.collect_backend_oof",
        lambda rows, names, window=5, embargo=None: {
            "lightgbm": [(0.8, 1, {})] * 15 + [(0.2, 0, {})] * 15,
            "hist_gb": [(0.7, 1, {})] * 15 + [(0.3, 0, {})] * 15,
            "logreg": [(0.6, 1, {})] * 15 + [(0.4, 0, {})] * 15,
        },
    )
    monkeypatch.setattr(
        "betdash.models.trainer.compare_backends_by_simulation",
        lambda oof, **kwargs: {},
    )
    monkeypatch.setattr(
        "betdash.models.trainer.fit_backend",
        lambda name, X, y, **kwargs: {"type": name, "model": object()},
    )

    fitted = trainer._fit_model(rows)

    assert fitted["type"] == "lightgbm"


def test_trainer_predicts_with_lightgbm_backend(monkeypatch):
    monkeypatch.setattr("betdash.models.trainer.predict_backend", lambda model, vector: 0.73)
    model = {
        "type": "lightgbm",
        "model": object(),
        "features": ["elo_p1"],
    }

    prob = Trainer._predict_with_model(model, {"elo_p1": 0.4})

    assert prob == pytest.approx(0.73)
