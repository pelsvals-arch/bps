from __future__ import annotations

import json

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.trainer import ModelRun, Trainer


def test_write_model_run_persists_oof_holdout_calibration_metrics(tmp_path) -> None:
    repo = Repository(str(tmp_path / "t.db"))
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    run = ModelRun(
        run_id="run-metrics", features_version="v-test", created_at="2026-12-12T00:00:00+00:00"
    )
    metrics = {
        "samples": 100,
        "oof_samples": 80,
        "oof_brier": 0.21,
        "oof_log_loss": 0.62,
        "calibration_ece": 0.03,
        "holdout": {"n": 20, "brier": 0.22, "log_loss": 0.63, "ece": 0.04},
        "holdout_brier": 0.22,
        "holdout_log_loss": 0.63,
    }
    trainer._write_model_run(run, metrics=metrics)

    with repo.connection() as conn:
        row = conn.execute(
            "SELECT metrics_json FROM model_runs WHERE run_id=?", (run.run_id,)
        ).fetchone()
    saved = json.loads(row["metrics_json"])
    assert saved["oof_brier"] == 0.21
    assert saved["oof_log_loss"] == 0.62
    assert saved["calibration_ece"] == 0.03
    assert saved["holdout"]["n"] == 20
    assert saved["holdout"]["brier"] == 0.22
    assert saved["holdout_log_loss"] == 0.63


def test_light_metrics_contains_observability_keys(tmp_path) -> None:
    repo = Repository(str(tmp_path / "t.db"))
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))

    metrics = trainer._light_metrics([{"sport": "tennis"}], [])
    for key in [
        "oof_samples",
        "oof_brier",
        "oof_log_loss",
        "calibration_ece",
        "holdout_days",
        "holdout",
    ]:
        assert key in metrics
    assert metrics["heavy_metrics"] is False
    assert metrics["holdout"]["n"] == 0
