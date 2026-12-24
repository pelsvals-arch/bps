import json

import pytest

from betdash.models import backend_tuning
from betdash.models.backend_tuning import (
    DEFAULT_GRIDS,
    PARAM_WHITELIST,
    current_backend_params,
    evaluate_config,
    load_backend_tuning,
    save_backend_tuning,
    tune_backend,
    tuning_path,
)


def _rows(count=6):
    return [
        {
            "features": {"x": float(index)},
            "actual": index % 2,
            "event_start_at": f"2026-01-0{index + 1}T10:00:00+00:00",
        }
        for index in range(count)
    ]


def test_default_grids_only_use_whitelisted_params():
    assert {"hist_gb", "xgboost", "catboost"} <= set(DEFAULT_GRIDS)
    # LightGBM quarantined: CVE-2026-92786 has no patched release and the
    # ROCm smoke fails (librccl.so.1); tuning must never select it.
    assert "lightgbm" not in DEFAULT_GRIDS
    for backend, grid in DEFAULT_GRIDS.items():
        assert grid
        for params in grid:
            assert params
            assert set(params) <= PARAM_WHITELIST[backend]


def test_evaluate_config_scores_collected_pairs(monkeypatch):
    monkeypatch.setattr(
        backend_tuning,
        "_collect_pairs",
        lambda rows, backend, params, window, embargo: [(0.8, 1, {}), (0.2, 0, {})],
    )

    scores = evaluate_config(_rows(), "hist_gb", {"max_iter": 10})

    assert scores["n"] == 2
    assert scores["brier"] == pytest.approx((0.04 + 0.04) / 2)
    assert scores["log_loss"] == pytest.approx(0.2231435513142097, rel=1e-6)


def test_evaluate_config_rejects_empty_rows():
    with pytest.raises(ValueError, match="no rows"):
        evaluate_config([], "hist_gb")


def test_evaluate_config_forwards_params_to_collector(monkeypatch):
    seen = {}

    def fake_collect(rows, backend, params, window, embargo):
        seen.update({"rows": rows, "backend": backend, "params": params, "window": window})
        return []

    monkeypatch.setattr(backend_tuning, "_collect_pairs", fake_collect)

    evaluate_config(_rows(3), "xgboost", {"max_depth": 2}, window=7)

    assert seen["backend"] == "xgboost"
    assert seen["params"] == {"max_depth": 2}
    assert seen["window"] == 7
    assert len(seen["rows"]) == 3


def test_tune_backend_picks_lowest_log_loss(monkeypatch):
    def fake_evaluate(rows, backend, params, window=5, embargo=None):
        penalty = float((params or {}).get("max_iter", 0)) / 10.0
        return {"n": 100, "brier": 0.2 - penalty * 0.01, "log_loss": 0.6 - penalty * 0.01}

    monkeypatch.setattr(backend_tuning, "evaluate_config", fake_evaluate)

    report = tune_backend(
        _rows(),
        "hist_gb",
        grid=[{"max_iter": 10}, {"max_iter": 30}, {"max_iter": 20}],
    )

    assert report["backend"] == "hist_gb"
    assert report["best"]["params"] == {"max_iter": 30}
    assert report["best"]["log_loss"] == pytest.approx(0.57)
    assert [row["params"] for row in report["leaderboard"]] == [
        {"max_iter": 30},
        {"max_iter": 20},
        {"max_iter": 10},
    ]
    assert report["evaluated"] == 3


def test_tune_backend_reports_baseline_and_improvement(monkeypatch):
    def fake_evaluate(rows, backend, params, window=5, embargo=None):
        value = 0.60 if params else 0.65
        return {"n": 10, "brier": value / 2, "log_loss": value}

    monkeypatch.setattr(backend_tuning, "evaluate_config", fake_evaluate)

    report = tune_backend(_rows(), "hist_gb", grid=[{"max_iter": 20}])

    assert report["baseline"]["log_loss"] == pytest.approx(0.65)
    assert report["best"]["log_loss"] == pytest.approx(0.60)
    assert report["improvement"] == pytest.approx(0.05)


def test_tune_backend_respects_max_configs(monkeypatch):
    seen = []

    def fake_evaluate(rows, backend, params, window=5, embargo=None):
        seen.append(params)
        return {"n": 10, "brier": 0.2, "log_loss": 0.6}

    monkeypatch.setattr(backend_tuning, "evaluate_config", fake_evaluate)

    report = tune_backend(
        _rows(),
        "hist_gb",
        grid=[{"max_iter": 10}, {"max_iter": 20}, {"max_iter": 30}],
        max_configs=2,
    )

    assert report["evaluated"] == 2
    assert seen[0] == {}  # baseline (stock defaults) first
    assert len(seen) == 3


def test_tune_backend_skips_configs_below_min_samples(monkeypatch):
    def fake_evaluate(rows, backend, params, window=5, embargo=None):
        n = 5 if params else 50
        return {"n": n, "brier": 0.2, "log_loss": 0.6}

    monkeypatch.setattr(backend_tuning, "evaluate_config", fake_evaluate)

    report = tune_backend(_rows(), "hist_gb", grid=[{"max_iter": 20}], min_samples=10)

    assert report["best"] is None
    assert report["leaderboard"] == []


def test_tune_backend_rejects_empty_grid_and_unknown_backend():
    with pytest.raises(ValueError, match="no configs"):
        tune_backend(_rows(), "hist_gb", grid=[])
    with pytest.raises(ValueError, match="no default grid"):
        tune_backend(_rows(), "logreg")


def test_save_and_load_roundtrip(tmp_path):
    path = tmp_path / "tuning.json"
    report = {
        "backend": "hist_gb",
        "tuned_at": "2026-12-11T00:00:00+00:00",
        "best": {"params": {"max_iter": 10}, "n": 4, "brier": 0.2, "log_loss": 0.6},
        "baseline": {"n": 4, "brier": 0.22, "log_loss": 0.62},
        "improvement": 0.02,
    }

    saved = save_backend_tuning(report, path)

    assert saved == path
    assert load_backend_tuning(path)["best"]["params"] == {"max_iter": 10}
    assert json.loads(path.read_text(encoding="utf-8"))["backend"] == "hist_gb"
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize(
    "payload",
    [
        "{not json",
        json.dumps([]),
        json.dumps({"backend": "bogus", "best": {"params": {}}}),
        json.dumps({"backend": "hist_gb", "best": {}}),
        json.dumps({"backend": "hist_gb", "best": {"params": {"max_iter": "ten"}}}),
    ],
)
def test_load_returns_none_for_invalid_payload(tmp_path, payload):
    path = tmp_path / "bad.json"
    path.write_text(payload, encoding="utf-8")

    assert load_backend_tuning(path) is None


def test_load_returns_none_for_missing_file(tmp_path):
    assert load_backend_tuning(tmp_path / "absent.json") is None


def test_current_backend_params_filters_and_caches(tmp_path):
    path = tmp_path / "tuning.json"
    save_backend_tuning(
        {
            "backend": "xgboost",
            "best": {"params": {"n_estimators": 60, "max_depth": 4, "random_state": 7}},
        },
        path,
    )

    assert current_backend_params("xgboost", path) == {"n_estimators": 60, "max_depth": 4}
    assert current_backend_params("lightgbm", path) is None

    backend_tuning.reset_cache()
    save_backend_tuning(
        {"backend": "xgboost", "best": {"params": {"n_estimators": 20, "max_depth": 2}}},
        path,
    )

    assert current_backend_params("xgboost", path) == {"n_estimators": 20, "max_depth": 2}


def test_current_backend_params_uses_env_override(tmp_path, monkeypatch):
    path = tmp_path / "env.json"
    save_backend_tuning({"backend": "hist_gb", "best": {"params": {"max_iter": 50}}}, path)
    monkeypatch.setenv("BETDASH_BACKEND_TUNING", str(path))

    assert current_backend_params("hist_gb") == {"max_iter": 50}


def test_tuning_path_defaults_to_data_dir(monkeypatch):
    monkeypatch.delenv("BETDASH_BACKEND_TUNING", raising=False)

    assert tuning_path().name == "backend_tuning.json"
    assert tuning_path().parent.name == "data"


def test_collect_pairs_returns_oof_predictions(monkeypatch):
    seen = {}

    def fake_fit(name, X, y, params=None):
        seen["name"] = name
        seen["params"] = params
        return {"mock": True}

    monkeypatch.setattr(backend_tuning, "fit_backend", fake_fit)
    monkeypatch.setattr(backend_tuning, "predict_backend", lambda model, vector: 0.7)

    pairs = backend_tuning._collect_pairs(_rows(8), "hist_gb", {"max_iter": 10}, 3, None)

    assert pairs
    assert all(isinstance(probability, float) for probability, _actual, _row in pairs)
    assert seen["params"] == {"max_iter": 10}
