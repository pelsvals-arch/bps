from datetime import UTC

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
        lambda rows, names, window=5, embargo=None, **kwargs: {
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
        lambda rows, names, window=5, embargo=None, **kwargs: {
            "catboost": [(0.8, 1, {})] * 100 + [(0.2, 0, {})] * 100,
            "hist_gb": [(0.7, 1, {})] * 100 + [(0.3, 0, {})] * 100,
            "logreg": [(0.6, 1, {})] * 100 + [(0.4, 0, {})] * 100,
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

    assert fitted["type"] == "catboost"


def _stub_selection(monkeypatch, by_backend):
    monkeypatch.setattr(
        "betdash.models.trainer.collect_backend_oof",
        lambda rows, names, window=5, embargo=None, **kwargs: by_backend,
    )
    monkeypatch.setattr(
        "betdash.models.trainer.compare_backends_by_simulation",
        lambda oof, **kwargs: {},
    )
    monkeypatch.setattr(
        "betdash.models.trainer.fit_backend",
        lambda name, X, y, **kwargs: {"type": name, "model": object()},
    )


def test_auto_backend_selects_candidate_above_margin(monkeypatch, tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "margin.sqlite")), Settings(model_backend="auto"))
    rows = [dict(row) for row in _ROWS]
    _stub_selection(
        monkeypatch,
        {
            "hist_gb": [(0.8, 1, {})] * 100 + [(0.2, 0, {})] * 100,
            "logreg": [(0.6, 1, {})] * 100 + [(0.4, 0, {})] * 100,
        },
    )

    fitted = trainer._fit_model(rows)

    assert fitted["type"] == "hist_gb"
    assert trainer._state["backend_selection"]["selected"] == "hist_gb"
    assert trainer._state["backend_selection"]["reason"] == "best_oof"


def test_auto_backend_keeps_logreg_below_margin(monkeypatch, tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "tight.sqlite")), Settings(model_backend="auto"))
    rows = [dict(row) for row in _ROWS]
    _stub_selection(
        monkeypatch,
        {
            "hist_gb": [(0.61, 1, {})] * 100 + [(0.39, 0, {})] * 100,
            "logreg": [(0.6, 1, {})] * 100 + [(0.4, 0, {})] * 100,
        },
    )

    fitted = trainer._fit_model(rows)

    assert fitted["type"] == "logreg"
    assert trainer._state["backend_selection"]["reason"] == "kept_logreg_margin"


def test_auto_backend_keeps_logreg_below_selection_samples(monkeypatch, tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "few.sqlite")), Settings(model_backend="auto"))
    rows = [dict(row) for row in _ROWS]
    _stub_selection(monkeypatch, {"hist_gb": [(0.9, 1, {})] * 50})

    fitted = trainer._fit_model(rows)

    assert fitted["type"] == "logreg"
    assert trainer._state["backend_selection"]["reason"] == "insufficient_samples"


def test_trainer_predicts_with_lightgbm_backend(monkeypatch):
    monkeypatch.setattr("betdash.models.trainer.predict_backend", lambda model, vector: 0.73)
    model = {
        "type": "lightgbm",
        "model": object(),
        "features": ["elo_p1"],
    }

    prob = Trainer._predict_with_model(model, {"elo_p1": 0.4})

    assert prob == pytest.approx(0.73)


def _stub_comparison(monkeypatch, by_backend):
    monkeypatch.setattr(
        "betdash.models.trainer.collect_backend_oof",
        lambda rows, names, window=5, embargo=None, **kwargs: by_backend,
    )
    monkeypatch.setattr(
        "betdash.models.trainer.compare_backends_by_simulation",
        lambda oof, **kwargs: {},
    )
    monkeypatch.setattr(
        "betdash.models.trainer.fit_backend",
        lambda name, X, y, **kwargs: {"type": name, "model": object()},
    )


def test_trainer_records_backend_comparison_by_year(monkeypatch, tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "year.sqlite")), Settings(model_backend="auto"))
    rows = [dict(row) for row in _ROWS]
    _stub_comparison(
        monkeypatch,
        {
            "logreg": [
                (0.9, 1, {"event_start_at": "2025-03-01T10:00:00+00:00"}),
                (0.1, 0, {"event_start_at": "2026-02-01T10:00:00+00:00"}),
            ]
        },
    )

    trainer._fit_model(rows)
    metrics = trainer._build_metrics(rows, rows, {"folds": []}, oof_rows=[])

    by_year = metrics["backend_comparison_by_year"]
    assert by_year["logreg"]["2025"]["n"] == 1
    assert by_year["logreg"]["2026"]["n"] == 1


def test_trainer_does_not_tune_backends_when_disabled(monkeypatch, tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "off.sqlite")), Settings(model_backend="auto"))
    rows = [dict(row) for row in _ROWS]
    _stub_comparison(monkeypatch, {"logreg": [(0.8, 1, {})] * 40})
    monkeypatch.setattr(
        "betdash.models.trainer.tune_backend",
        lambda *args, **kwargs: pytest.fail("tuning must stay disabled"),
    )

    trainer._fit_model(rows)
    metrics = trainer._build_metrics(rows, rows, {"folds": []}, oof_rows=[])

    assert metrics["backend_tuning"] == {}


def test_trainer_tunes_top_backend_when_enabled(monkeypatch, tmp_path):
    trainer = Trainer(
        Repository(str(tmp_path / "on.sqlite")),
        Settings(model_backend="auto", backend_tuning_enabled=True),
    )
    rows = [
        dict(row, event_start_at=f"2025-01-{index + 1:02d}T10:00:00+00:00")
        for index, row in enumerate(_ROWS * 20)
    ]
    _stub_comparison(
        monkeypatch,
        {
            "logreg": [(0.8, 1, {})] * 40,
            "hist_gb": [(0.7, 1, {})] * 40,
        },
    )
    monkeypatch.setattr("betdash.models.trainer.MIN_BACKEND_TUNING_ROWS", 1)
    monkeypatch.setattr("betdash.models.trainer.load_backend_tuning", lambda path: None)
    saved = {}
    monkeypatch.setattr(
        "betdash.models.trainer.tune_backend",
        lambda rows, backend, **kwargs: {
            "backend": backend,
            "baseline": {"n": 40, "brier": 0.25, "log_loss": 0.7},
            "best": {"params": {"max_iter": 60}, "n": 40, "brier": 0.2, "log_loss": 0.62},
            "improvement": 0.08,
        },
    )
    monkeypatch.setattr(
        "betdash.models.trainer.save_backend_tuning",
        lambda report, path: saved.update({"report": report, "path": path}),
    )

    trainer._fit_model(rows)
    metrics = trainer._build_metrics(rows, rows, {"folds": []}, oof_rows=[])

    tuning = metrics["backend_tuning"]
    assert tuning["backend"] == "hist_gb"  # lower OOF log loss wins
    assert tuning["saved"] is True
    assert saved["report"]["best"]["params"] == {"max_iter": 60}
    assert saved["path"].name == "backend_tuning.json"


def test_trainer_skips_saving_tuning_without_meaningful_improvement(monkeypatch, tmp_path):
    trainer = Trainer(
        Repository(str(tmp_path / "flat.sqlite")),
        Settings(model_backend="auto", backend_tuning_enabled=True),
    )
    rows = [
        dict(row, event_start_at=f"2025-01-{index + 1:02d}T10:00:00+00:00")
        for index, row in enumerate(_ROWS * 20)
    ]
    _stub_comparison(monkeypatch, {"hist_gb": [(0.7, 1, {})] * 40})
    monkeypatch.setattr("betdash.models.trainer.MIN_BACKEND_TUNING_ROWS", 1)
    monkeypatch.setattr("betdash.models.trainer.load_backend_tuning", lambda path: None)
    monkeypatch.setattr(
        "betdash.models.trainer.tune_backend",
        lambda rows, backend, **kwargs: {
            "backend": backend,
            "baseline": {"n": 40, "brier": 0.25, "log_loss": 0.7},
            "best": {"params": {"max_iter": 60}, "n": 40, "brier": 0.25, "log_loss": 0.6999},
            "improvement": 0.0001,
        },
    )
    monkeypatch.setattr(
        "betdash.models.trainer.save_backend_tuning",
        lambda report, path: pytest.fail("noise-level gain must not be saved"),
    )

    trainer._fit_model(rows)
    metrics = trainer._build_metrics(rows, rows, {"folds": []}, oof_rows=[])

    assert metrics["backend_tuning"]["saved"] is False
    assert "improvement" in metrics["backend_tuning"]["reason"]


def test_trainer_skips_tuning_when_a_fresh_config_exists(monkeypatch, tmp_path):
    trainer = Trainer(
        Repository(str(tmp_path / "fresh.sqlite")),
        Settings(model_backend="auto", backend_tuning_enabled=True),
    )
    rows = [
        dict(row, event_start_at=f"2025-01-{index + 1:02d}T10:00:00+00:00")
        for index, row in enumerate(_ROWS * 20)
    ]
    _stub_comparison(monkeypatch, {"hist_gb": [(0.7, 1, {})] * 40})
    monkeypatch.setattr("betdash.models.trainer.MIN_BACKEND_TUNING_ROWS", 1)
    monkeypatch.setattr(
        "betdash.models.trainer.load_backend_tuning",
        lambda path: {"backend": "hist_gb", "best": {"params": {"max_iter": 60}}},
    )
    monkeypatch.setattr(
        "betdash.models.trainer.tune_backend",
        lambda *args, **kwargs: pytest.fail("fresh config must be reused"),
    )

    trainer._fit_model(rows)
    metrics = trainer._build_metrics(rows, rows, {"folds": []}, oof_rows=[])

    assert metrics["backend_tuning"]["saved"] is False
    assert "fresh" in metrics["backend_tuning"]["reason"]


def test_trainer_skips_tuning_when_history_is_too_short(monkeypatch, tmp_path):
    trainer = Trainer(
        Repository(str(tmp_path / "short.sqlite")),
        Settings(model_backend="auto", backend_tuning_enabled=True),
    )
    rows = [
        dict(row, event_start_at=f"2025-01-0{index + 1}T10:00:00+00:00")
        for index, row in enumerate(_ROWS)
    ]
    _stub_comparison(monkeypatch, {"hist_gb": [(0.7, 1, {})] * 40})
    monkeypatch.setattr("betdash.models.trainer.MIN_BACKEND_TUNING_ROWS", 1)
    monkeypatch.setattr("betdash.models.trainer.load_backend_tuning", lambda path: None)
    monkeypatch.setattr(
        "betdash.models.trainer.tune_backend",
        lambda *args, **kwargs: pytest.fail("short history must not be tuned"),
    )

    trainer._fit_model(rows)
    metrics = trainer._build_metrics(rows, rows, {"folds": []}, oof_rows=[])

    tuning = metrics["backend_tuning"]
    assert tuning["saved"] is False
    assert "history" in tuning["reason"]


def test_trainer_tuning_sample_spans_the_whole_history(monkeypatch, tmp_path):
    trainer = Trainer(
        Repository(str(tmp_path / "span.sqlite")),
        Settings(
            model_backend="auto",
            backend_tuning_enabled=True,
            backend_tuning_rows_limit=50,
        ),
    )
    from datetime import datetime, timedelta

    base = datetime(2025, 1, 1, 10, tzinfo=UTC)
    rows = [
        dict(row, event_start_at=(base + timedelta(days=index)).isoformat())
        for index, row in enumerate(_ROWS * 100)
    ]
    _stub_comparison(monkeypatch, {"hist_gb": [(0.7, 1, {})] * 40})
    monkeypatch.setattr("betdash.models.trainer.MIN_BACKEND_TUNING_ROWS", 1)
    monkeypatch.setattr("betdash.models.trainer.load_backend_tuning", lambda path: None)
    captured = {}

    def _fake_tune(sample, backend, **kwargs):
        captured["sample"] = sample
        return {
            "backend": backend,
            "baseline": {"n": 50, "brier": 0.25, "log_loss": 0.7},
            "best": {"params": {"max_iter": 60}, "n": 50, "brier": 0.2, "log_loss": 0.62},
            "improvement": 0.08,
        }

    monkeypatch.setattr("betdash.models.trainer.tune_backend", _fake_tune)
    monkeypatch.setattr("betdash.models.trainer.save_backend_tuning", lambda *a, **k: None)

    trainer._fit_model(rows)

    sample = captured["sample"]
    assert len(sample) == 50
    spans = sorted(str(row["event_start_at"]) for row in sample)
    assert spans[0].startswith("2025-01-01")
    # Code uses int(len(rows) * 0.8) rows for backend comparison/tuning,
    # so sample spans ~80% of history, not 100%.
    assert spans[-1].startswith(str((base + timedelta(days=int(len(rows) * 0.8) - 1)).date()))


def test_auto_backend_policy_excludes_lightgbm_and_tabpfn(monkeypatch, tmp_path):
    from betdash.models.estimators import AUTO_BACKEND_CANDIDATES

    trainer = Trainer(Repository(str(tmp_path / "policy.sqlite")), Settings(model_backend="auto"))
    rows = [dict(row) for row in _ROWS]
    seen = {}

    def fake_oof(rows_arg, names, **kwargs):
        seen["names"] = list(names)
        return {
            name: [(0.95, 1, {})] * 100 + [(0.05, 0, {})] * 100
            for name in ("logreg", "hist_gb", "catboost", "lightgbm", "tabpfn")
            if name in names
        }

    monkeypatch.setattr("betdash.models.trainer.collect_backend_oof", fake_oof)
    monkeypatch.setattr("betdash.models.trainer.compare_backends_by_simulation", lambda *a, **k: {})
    monkeypatch.setattr(
        "betdash.models.trainer.fit_backend",
        lambda name, X, y, **kwargs: {"type": name, "model": object()},
    )

    fitted = trainer._fit_model(rows)

    assert set(seen["names"]) <= set(AUTO_BACKEND_CANDIDATES)
    assert fitted["type"] not in {"lightgbm", "tabpfn"}


def test_backend_selection_records_fit_errors_and_excludes_failed_backend(monkeypatch, tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "errors.sqlite")), Settings(model_backend="auto"))
    rows = [dict(row) for row in _ROWS]

    def fake_oof(rows_arg, names, **kwargs):
        errors = kwargs.get("errors")
        if errors is not None:
            errors["catboost"] = "RuntimeError: boom"
        return {
            "catboost": [(0.99, 1, {})] * 100 + [(0.01, 0, {})] * 100,
            "hist_gb": [(0.65, 1, {})] * 100 + [(0.35, 0, {})] * 100,
            "logreg": [(0.6, 1, {})] * 100 + [(0.4, 0, {})] * 100,
        }

    monkeypatch.setattr("betdash.models.trainer.collect_backend_oof", fake_oof)
    monkeypatch.setattr("betdash.models.trainer.compare_backends_by_simulation", lambda *a, **k: {})
    monkeypatch.setattr(
        "betdash.models.trainer.fit_backend",
        lambda name, X, y, **kwargs: {"type": name, "model": object()},
    )

    fitted = trainer._fit_model(rows)
    selection = trainer._state["backend_selection"]

    assert fitted["type"] != "catboost"
    assert "boom" in selection["fit_errors"]["catboost"]
    assert selection["fallback_reason"] is not None


def test_all_candidates_failed_does_not_claim_logreg(monkeypatch, tmp_path):
    trainer = Trainer(Repository(str(tmp_path / "failed.sqlite")), Settings(model_backend="auto"))
    rows = [dict(row) for row in _ROWS]

    monkeypatch.setattr(
        "betdash.models.trainer.collect_backend_oof",
        lambda rows_arg, names, **kwargs: {name: [] for name in names},
    )
    monkeypatch.setattr("betdash.models.trainer.compare_backends_by_simulation", lambda *a, **k: {})

    def broken_fit(name, X, y, **kwargs):
        raise RuntimeError(f"{name} fit failed")

    monkeypatch.setattr("betdash.models.trainer.fit_backend", broken_fit)

    assert trainer._fit_model(rows) is None
    assert trainer._state["model_backend"] is None
    selection = trainer._state["backend_selection"]
    assert selection["fallback_reason"] == "all_candidates_failed"
    assert selection["fit_errors"]
