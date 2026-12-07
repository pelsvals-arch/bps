from datetime import timedelta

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
    assert "lightgbm" in estimators.available_backends()


def test_lightgbm_uses_conservative_small_data_params():
    from betdash.models.estimators import fit_backend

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

    def fake_windows(rows, window, embargo, row_time):
        seen.append((window, embargo))
        return iter(())

    monkeypatch.setattr(estimators, "walk_forward_windows", fake_windows)

    estimators.collect_backend_oof([], ["logreg"], window=5, embargo=timedelta(hours=4))

    assert seen == [(5, timedelta(hours=4))]


def test_collect_backend_oof_defaults_to_zero_embargo(monkeypatch):
    seen = []

    def fake_windows(rows, window, embargo, row_time):
        seen.append(embargo)
        return iter(())

    monkeypatch.setattr(estimators, "walk_forward_windows", fake_windows)

    estimators.collect_backend_oof([], ["logreg"])

    assert seen == [timedelta(0)]


def test_compare_backends_forwards_embargo(monkeypatch):
    seen = []

    def fake_oof(rows, names, window=5, embargo=timedelta(0)):
        seen.append(embargo)
        return {}

    monkeypatch.setattr(estimators, "collect_backend_oof", fake_oof)

    assert estimators.compare_backends([], ["logreg"], embargo=timedelta(hours=4)) == {}
    assert seen == [timedelta(hours=4)]
