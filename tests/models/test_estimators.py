import math
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest

import betdash.models.estimators as estimators
from betdash.models.estimators import (
    available_backends,
    compare_backends,
    fit_backend,
    predict_backend,
)


def test_available_backends_always_contains_builtin_backends():
    names = available_backends()
    assert "logreg" in names
    assert "hist_gb" in names


def test_fit_predict_hist_gb_returns_probability():
    model = fit_backend("hist_gb", [[0.0], [1.0], [2.0], [3.0]], [0, 0, 1, 1])
    assert 0.0 < predict_backend(model, [3.0]) <= 1.0


def test_available_backends_includes_lightgbm_when_installed(monkeypatch):
    import betdash.models.estimators as estimators

    monkeypatch.setattr(estimators.importlib.util, "find_spec", lambda name: object())
    assert "lightgbm" in estimators.available_backends(smoke=False)


def test_lightgbm_uses_conservative_small_data_params(monkeypatch):
    from betdash.models.estimators import fit_backend

    class FakeLGBM:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def fit(self, X, y):
            return self

        def get_params(self):
            return dict(self.kwargs)

    monkeypatch.setitem(sys.modules, "lightgbm", types.SimpleNamespace(LGBMClassifier=FakeLGBM))
    monkeypatch.setattr(estimators, "available_backends", lambda *a, **k: ["lightgbm"])
    model = fit_backend("lightgbm", [[0.0], [1.0]], [0, 1])
    assert model.get_params()["n_estimators"] == 50
    assert model.get_params()["num_leaves"] == 7
    assert model.get_params()["min_child_samples"] == 20
    assert model.get_params()["verbose"] == -1


def test_xgboost_disables_verbosity_without_unused_params(monkeypatch):
    from betdash.models import estimators

    class FakeXGB:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def fit(self, X, y):
            self.fitted = True
            return self

        def get_params(self):
            return dict(self.kwargs)

    monkeypatch.setattr(
        estimators.importlib.util, "find_spec", lambda name: object() if name == "xgboost" else None
    )
    monkeypatch.setitem(
        __import__("sys").modules, "xgboost", type("M", (), {"XGBClassifier": FakeXGB})
    )
    model = estimators.fit_backend("xgboost", [[0.0], [1.0]], [0, 1])
    params = model.get_params()
    assert params["verbosity"] == 0
    assert "suppress_warnings" not in params


def _fake_xgboost(monkeypatch):
    from betdash.models import estimators

    class FakeXGB:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def fit(self, X, y):
            return self

        def get_params(self):
            return dict(self.kwargs)

    monkeypatch.setattr(
        estimators.importlib.util, "find_spec", lambda name: object() if name == "xgboost" else None
    )
    monkeypatch.setitem(
        __import__("sys").modules, "xgboost", type("M", (), {"XGBClassifier": FakeXGB})
    )
    return FakeXGB


def test_fit_backend_applies_tuned_params_and_drops_unknown_keys(monkeypatch):
    _fake_xgboost(monkeypatch)
    monkeypatch.setattr(
        "betdash.models.backend_tuning.current_backend_params",
        lambda name, path=None: {"n_estimators": 60, "max_depth": 4, "random_state": 7, "bogus": 1},
    )

    params = estimators.fit_backend("xgboost", [[0.0], [1.0]], [0, 1]).get_params()

    assert params["n_estimators"] == 60
    assert params["max_depth"] == 4
    assert params["random_state"] == 0
    assert "bogus" not in params


def test_fit_backend_explicit_params_replace_tuned_file(monkeypatch):
    _fake_xgboost(monkeypatch)
    monkeypatch.setattr(
        "betdash.models.backend_tuning.current_backend_params",
        lambda name, path=None: {"n_estimators": 60, "max_depth": 4},
    )

    params = estimators.fit_backend(
        "xgboost", [[0.0], [1.0]], [0, 1], params={"max_depth": 2}
    ).get_params()

    assert params["max_depth"] == 2
    assert params["n_estimators"] == 100


def test_fit_backend_ignores_tuning_for_logreg(monkeypatch):
    monkeypatch.setattr(
        "betdash.models.backend_tuning.current_backend_params",
        lambda name, path=None: (_ for _ in ()).throw(AssertionError("must not read tuning")),
    )

    model = estimators.fit_backend("logreg", [[0.0], [1.0]], [0, 1])

    assert model.predict_proba([[1.0]])[0][1] > 0.5


def test_scores_by_year_groups_pairs_per_backend():
    report = estimators.scores_by_year(
        {
            "logreg": [
                (0.9, 1, {"event_start_at": "2025-05-01T10:00:00+00:00"}),
                (0.8, 1, {"event_start_at": "2025-06-01T10:00:00+00:00"}),
                (0.2, 0, {"event_start_at": "2026-01-01T10:00:00+00:00"}),
            ]
        }
    )

    assert set(report["logreg"]) == {2025, 2026}
    assert report["logreg"][2025]["n"] == 2
    assert report["logreg"][2026]["brier"] == pytest.approx(0.04)


def test_scores_by_year_keeps_backends_without_pairs():
    assert estimators.scores_by_year({"hist_gb": []}) == {"hist_gb": {}}


def test_compare_backends_reports_n_and_log_loss():
    rows = [
        {
            "features": {"x": float(i)},
            "actual": i % 2,
            "event_start_at": f"2026-01-0{i + 1}T10:00:00+00:00",
        }
        for i in range(7)
    ]
    report = compare_backends(rows, ["logreg", "hist_gb"], window=3)
    for name in ("logreg", "hist_gb"):
        assert "n" in report[name]
        assert "log_loss" in report[name]
        assert report[name]["n"] > 0


def test_collect_backend_oof_passes_embargo_to_walk_forward(monkeypatch):
    seen = []

    def fake_windows(rows, window, embargo, row_time, **kwargs):
        seen.append((window, embargo))
        return iter(())

    monkeypatch.setattr(estimators, "walk_forward_windows", fake_windows)

    estimators.collect_backend_oof([], ["logreg"], window=5, embargo=timedelta(hours=4))

    assert seen == [(5, timedelta(hours=4))]


def test_collect_backend_oof_defaults_to_zero_embargo(monkeypatch):
    seen = []

    def fake_windows(rows, window, embargo, row_time, **kwargs):
        seen.append(embargo)
        return iter(())

    monkeypatch.setattr(estimators, "walk_forward_windows", fake_windows)

    estimators.collect_backend_oof([], ["logreg"])

    assert seen == [timedelta(0)]


def test_collect_backend_oof_passes_min_train_rows_to_walk_forward(monkeypatch):
    calls = {}

    def fake_windows(rows, window, embargo, row_time, **kwargs):
        calls.update(kwargs)
        return iter(())

    monkeypatch.setattr(estimators, "walk_forward_windows", fake_windows)

    estimators.collect_backend_oof([], ["logreg"], min_train_rows=500)

    assert calls == {"min_train_rows": 500}


def test_compare_backends_forwards_embargo(monkeypatch):
    seen = []

    def fake_oof(rows, names, window=5, embargo=timedelta(0), **kwargs):
        seen.append(embargo)
        return {}

    monkeypatch.setattr(estimators, "collect_backend_oof", fake_oof)

    assert estimators.compare_backends([], ["logreg"], embargo=timedelta(hours=4)) == {}
    assert seen == [timedelta(hours=4)]


def test_available_backends_skips_dependencies_that_fail_to_probe(monkeypatch):
    def failing_find_spec(name):
        raise ImportError(name)

    monkeypatch.setattr(estimators.importlib.util, "find_spec", failing_find_spec)

    assert estimators.available_backends() == ["logreg", "hist_gb"]


def test_fit_backend_rejects_unavailable_optional_backends(monkeypatch):
    monkeypatch.setattr(estimators, "available_backends", lambda *a, **k: ["logreg", "hist_gb"])

    with pytest.raises(RuntimeError, match="xgboost is not installed"):
        estimators.fit_backend("xgboost", [[0.0], [1.0]], [0, 1])
    with pytest.raises(RuntimeError, match="lightgbm is not installed"):
        estimators.fit_backend("lightgbm", [[0.0], [1.0]], [0, 1])
    with pytest.raises(RuntimeError, match="tabpfn is not installed"):
        estimators.fit_backend("tabpfn", [[0.0], [1.0]], [0, 1])


def test_fit_backend_tabpfn_wires_version_path_and_device(monkeypatch):
    created = {}

    class FakeTabPFN:
        @classmethod
        def create_default_for_version(cls, version, model_path, device):
            created["args"] = (version, model_path, device)
            return cls()

        def fit(self, X, y):
            created["fit"] = (X, y)
            return self

    fake_torch = types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: True))
    fake_tabpfn = types.SimpleNamespace(TabPFNClassifier=FakeTabPFN)
    fake_constants = types.SimpleNamespace(
        ModelVersion=types.SimpleNamespace(V3_5_FAST="v3.5-fast")
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "tabpfn", fake_tabpfn)
    monkeypatch.setitem(sys.modules, "tabpfn.constants", fake_constants)
    monkeypatch.setattr(estimators, "available_backends", lambda *a, **k: ["tabpfn"])

    model = estimators.fit_backend("tabpfn", [[0.0], [1.0]], [0, 1], model_path="/models/tabpfn")

    assert isinstance(model, FakeTabPFN)
    assert created["args"] == ("v3.5-fast", "/models/tabpfn", "cuda")
    assert created["fit"] == ([[0.0], [1.0]], [0, 1])


def test_predict_backend_falls_back_to_last_class_when_one_is_missing():
    class FakeEstimator:
        classes_ = [0, 2]

        def predict_proba(self, row):
            return [[0.3, 0.7]]

    assert estimators.predict_backend(FakeEstimator(), [1.0]) == 0.7


def test_row_time_treats_naive_timestamps_as_utc():
    parsed = estimators._row_time({"event_start_at": "2026-01-02T03:04:05"})

    assert parsed == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def test_vector_derives_feature_names_and_accepts_plain_sequences():
    assert estimators._vector({"features": {"b": 2, "a": "1"}}) == [1.0, 2.0]
    assert estimators._vector({"features": ["1.5", None]}) == [1.5, 0.0]


def test_scores_of_no_pairs_is_nan():
    scores = estimators._scores([])

    assert scores["n"] == 0
    assert math.isnan(scores["brier"])
    assert math.isnan(scores["log_loss"])


def test_collect_backend_oof_skips_backend_that_fails_to_fit(monkeypatch):
    rows = [
        {"features": {"x": 0.0}, "actual": 0, "event_start_at": "2026-01-01T00:00:00+00:00"},
        {"features": {"x": 1.0}, "actual": 1, "event_start_at": "2026-01-02T00:00:00+00:00"},
    ]

    def broken_fit(name, X, y):
        raise RuntimeError("boom")

    monkeypatch.setattr(estimators, "fit_backend", broken_fit)

    assert estimators.collect_backend_oof(rows, ["logreg"], window=1) == {"logreg": []}


def test_collect_backend_holdout_fits_on_train_and_predicts_holdout():
    train = [
        {"features": {"x": 0.0}, "actual": 0, "event_uid": "a"},
        {"features": {"x": 1.0}, "actual": 1, "event_uid": "b"},
    ]
    holdout = [{"features": {"x": 2.0}, "actual": 1, "event_uid": "c"}]

    pairs = estimators.collect_backend_holdout(train, holdout, ["logreg"])["logreg"]

    assert len(pairs) == 1
    probability, actual, row = pairs[0]
    assert 0.0 < probability < 1.0
    assert actual == 1
    assert row["event_uid"] == "c"


def test_collect_backend_holdout_passes_tabpfn_model_settings(monkeypatch):
    seen = {}

    def fake_fit(name, X, y, **kwargs):
        seen["name"] = name
        seen["kwargs"] = kwargs

        class FakeModel:
            classes_ = [0, 1]

            def predict_proba(self, rows):
                return [[0.25, 0.75] for _ in rows]

        return FakeModel()

    monkeypatch.setattr(estimators, "fit_backend", fake_fit)
    monkeypatch.setattr(estimators, "available_backends", lambda *a, **k: ["tabpfn"])

    train = [{"features": {"x": 0.0}, "actual": 0}]
    holdout = [{"features": {"x": 1.0}, "actual": 1}]
    estimators.collect_backend_holdout(
        train,
        holdout,
        ["tabpfn"],
        model_path="/tmp/tabpfn.safetensors",
        model_version="v3.5-fast",
    )

    assert seen["name"] == "tabpfn"
    assert seen["kwargs"] == {
        "model_path": "/tmp/tabpfn.safetensors",
        "model_version": "v3.5-fast",
    }


def test_collect_backend_holdout_returns_empty_when_a_side_is_empty():
    assert estimators.collect_backend_holdout([], [{"actual": 1}], ["logreg"]) == {"logreg": []}
    assert estimators.collect_backend_holdout([{"actual": 1}], [], ["logreg"]) == {"logreg": []}


def test_collect_backend_holdout_skips_backend_that_fails_to_fit(monkeypatch):
    def broken_fit(name, X, y):
        raise RuntimeError("boom")

    monkeypatch.setattr(estimators, "fit_backend", broken_fit)

    result = estimators.collect_backend_holdout(
        [{"features": {"x": 0.0}, "actual": 0}],
        [{"features": {"x": 1.0}, "actual": 1}],
        ["logreg"],
    )

    assert result == {"logreg": []}


def test_fit_backend_rejects_unknown_backend():
    with pytest.raises(ValueError, match="unknown backend"):
        estimators.fit_backend("bogus", [[0.0], [1.0]], [0, 1])


def test_row_time_falls_back_for_unparseable_timestamps():
    assert estimators._row_time({"event_start_at": "garbage"}) == datetime.min.replace(
        tzinfo=timezone.utc
    )


def test_blend_pairs_skips_rows_missing_on_the_right():
    left = [(0.2, 0, {"event_uid": "e1"})]

    assert estimators.blend_pairs(left, []) == []


def test_blend_pairs_skips_rows_with_conflicting_actuals():
    left = [(0.2, 0, {"event_uid": "e1"}), (0.6, 1, {"event_uid": "e2"})]
    right = [(0.4, 1, {"event_uid": "e1"}), (0.8, 1, {"event_uid": "e2"})]

    assert estimators.blend_pairs(left, right) == [(0.7, 1, {"event_uid": "e2"})]


def test_available_backends_requires_fit_smoke(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fail_xgboost(name, *args, **kwargs):
        if name == "xgboost" or name.startswith("xgboost."):
            raise ImportError("librccl.so.1 missing")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(
        estimators.importlib.util,
        "find_spec",
        lambda name: object() if name == "xgboost" else None,
    )
    monkeypatch.setattr(builtins, "__import__", fail_xgboost)
    estimators.reset_backend_probe_cache()

    assert "xgboost" not in estimators.available_backends()
    report = estimators.backend_probe_report()
    assert "xgboost" in report
    assert report["xgboost"]["available"] is False
    assert "librccl.so.1" in report["xgboost"]["reason"]


def test_available_backends_accepts_backend_passing_smoke(monkeypatch):
    class SmokeXGB:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def fit(self, X, y):
            return self

        def predict_proba(self, rows):
            return [[0.2, 0.8] for _ in rows]

    monkeypatch.setattr(
        estimators.importlib.util,
        "find_spec",
        lambda name: object() if name == "xgboost" else None,
    )
    monkeypatch.setitem(sys.modules, "xgboost", type("M", (), {"XGBClassifier": SmokeXGB}))
    estimators.reset_backend_probe_cache()

    assert "xgboost" in estimators.available_backends()
    assert estimators.backend_probe_report()["xgboost"]["smoke"] is True


def test_available_backends_smoke_false_lists_importable_research_backend(monkeypatch):
    monkeypatch.setattr(
        estimators.importlib.util,
        "find_spec",
        lambda name: object() if name == "tabpfn" else None,
    )
    estimators.reset_backend_probe_cache()

    assert "tabpfn" in estimators.available_backends(smoke=False)
    assert "tabpfn" not in estimators.available_backends()


def test_predict_backend_rejects_nonfinite_probability():
    class BrokenEstimator:
        classes_ = [0, 1]

        def predict_proba(self, rows):
            return [[0.5, float("nan")] for _ in rows]

    with pytest.raises(estimators.BackendPredictionError):
        estimators.predict_backend(BrokenEstimator(), [1.0])


def test_fit_backend_retries_xgboost_only_on_device_error(monkeypatch):
    from betdash.models import estimators as module

    attempts = []

    class DeviceFailingXGB:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def fit(self, X, y):
            attempts.append(dict(self.kwargs))
            if self.kwargs.get("device") == "cuda":
                raise RuntimeError("CUDA error: no kernel image")
            return self

    monkeypatch.setattr(
        module.importlib.util,
        "find_spec",
        lambda name: object() if name == "xgboost" else None,
    )
    monkeypatch.setitem(sys.modules, "xgboost", type("M", (), {"XGBClassifier": DeviceFailingXGB}))
    monkeypatch.setattr(module, "available_backends", lambda *a, **k: ["xgboost"])

    estimators.fit_backend("xgboost", [[0.0], [1.0]], [0, 1])
    assert len(attempts) == 2
    assert attempts[0]["device"] == "cuda"
    assert "device" not in attempts[1]

    attempts.clear()

    class ParamFailingXGB(DeviceFailingXGB):
        def fit(self, X, y):
            attempts.append(dict(self.kwargs))
            raise ValueError("bad hyperparameter")

    monkeypatch.setitem(sys.modules, "xgboost", type("M", (), {"XGBClassifier": ParamFailingXGB}))
    with pytest.raises(ValueError, match="bad hyperparameter"):
        estimators.fit_backend("xgboost", [[0.0], [1.0]], [0, 1])
    assert len(attempts) == 1


def test_collect_backend_oof_records_fit_errors(monkeypatch):
    def broken_fit(name, X, y, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(estimators, "fit_backend", broken_fit)
    errors: dict[str, str] = {}

    result = estimators.collect_backend_oof(
        [
            {"features": {"x": 0.0}, "actual": 0, "event_start_at": "2026-01-01T00:00:00+00:00"},
            {"features": {"x": 1.0}, "actual": 1, "event_start_at": "2026-01-02T00:00:00+00:00"},
        ],
        ["logreg"],
        window=1,
        errors=errors,
    )

    assert result == {"logreg": []}
    assert "boom" in errors["logreg"]


def test_collect_backend_holdout_records_fit_errors(monkeypatch):
    def broken_fit(name, X, y, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(estimators, "fit_backend", broken_fit)
    errors: dict[str, str] = {}

    result = estimators.collect_backend_holdout(
        [{"features": {"x": 0.0}, "actual": 0}],
        [{"features": {"x": 1.0}, "actual": 1}],
        ["logreg"],
        errors=errors,
    )

    assert result == {"logreg": []}
    assert "boom" in errors["logreg"]
