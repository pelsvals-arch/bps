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
