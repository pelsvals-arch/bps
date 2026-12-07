from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.trainer import Trainer

ROOT = Path(__file__).resolve().parents[2]


def _load():
    path = ROOT / "scripts" / "holdout_report.py"
    spec = importlib.util.spec_from_file_location("holdout_report_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _row(uid: str, days_ago: int, actual: int) -> dict:
    now = datetime.now(timezone.utc)
    return {
        "event_uid": uid,
        "event_start_at": (now - timedelta(days=days_ago)).isoformat(),
        "observed_at": (now - timedelta(days=days_ago, hours=2)).isoformat(),
        "features": {"x": float(actual)},
        "actual": actual,
        "market_p1": 0.5,
        "market_coverage": 2,
        "offered_odds": 2.0,
    }


def test_build_report_fits_only_on_pre_holdout_rows(tmp_path, monkeypatch):
    module = _load()
    trainer = Trainer(
        Repository(str(tmp_path / "h.sqlite")),
        Settings(checkpoint_dir=str(tmp_path / "ckpt")),
    )
    seen: list[str] = []

    def fake_fit(rows, **kwargs):
        seen.extend(str(row["event_uid"]) for row in rows)
        return {"type": "constant", "p": 0.5}

    monkeypatch.setattr(trainer, "_fit_model", fake_fit)
    monkeypatch.setattr(trainer, "_predict_with_model", lambda model, features: 0.5)

    report = module.build_report(
        [_row("old", 90, 1), _row("recent", 5, 1)], 60, trainer, resamples=50
    )

    assert seen == ["old"]
    assert report["train_rows"] == 1
    assert report["holdout_rows"] == 1
    assert report["holdout"]["n"] == 1
    assert report["bootstrap"]["resamples"] == 50


def test_render_report_prints_holdout_metrics():
    module = _load()
    report = {
        "days": 60,
        "rows": 2,
        "train_rows": 1,
        "holdout_rows": 1,
        "model_type": "constant",
        "holdout": {
            "n": 1,
            "log_loss": 0.5,
            "brier": 0.2,
            "accuracy": 1.0,
            "ece": 0.1,
            "market_log_loss": 0.6,
            "delta_log_loss": 0.1,
            "delta_brier": 0.05,
        },
        "bootstrap": {"delta_log_loss": {"mean": 0.1, "lo": 0.0, "hi": 0.2}},
        "segments": {},
    }

    text = module.render_report(report)

    assert "Holdout" in text
    assert "delta log-loss" in text
