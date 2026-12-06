from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]


def _load_daily_forecast():
    path = ROOT / "scripts" / "daily_forecast.py"
    spec = importlib.util.spec_from_file_location("daily_forecast_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_sackmann_training_rows_uses_repository_path(monkeypatch):
    daily_forecast = _load_daily_forecast()
    captured: dict[str, str] = {}

    class FakeRepo:
        path = "/tmp/example.sqlite"

    row = SimpleNamespace(
        event_uid="e1",
        start_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        p1="name:Player A",
        p2="name:Player B",
        actual=1,
        tour="ATP",
    )

    import train_sackmann_forecast

    def fake_load(path: str, since: str, limit: int):
        captured["path"] = path
        return [row]

    monkeypatch.setattr(train_sackmann_forecast, "load_sackmann_training_rows", fake_load)
    monkeypatch.setattr(
        daily_forecast,
        "build_features",
        lambda event, repo, as_of, cached_results: {},
    )

    rows = daily_forecast._sackmann_training_rows(FakeRepo())

    assert captured["path"] == "/tmp/example.sqlite"
    assert len(rows) == 1
    assert rows[0]["actual"] == 1


def test_blend_with_market_falls_back_on_degenerate_prediction():
    daily_forecast = _load_daily_forecast()
    market = {"p1": 0.62, "p2": 0.38, "source": "market_consensus"}
    coverage = {"feature_coverage": 0.8}
    p, decision, warning = daily_forecast._blend_with_market(0.999999, market, coverage)
    assert p == 0.62
    assert decision == "market_fallback"
    assert warning


def test_blend_with_market_blends_normal_prediction():
    daily_forecast = _load_daily_forecast()
    market = {"p1": 0.6, "p2": 0.4, "source": "market_consensus"}
    coverage = {"feature_coverage": 0.8}
    p, decision, warning = daily_forecast._blend_with_market(0.7, market, coverage)
    assert decision == "blend_market_model"
    assert warning is None
    assert 0.6 < p < 0.7
