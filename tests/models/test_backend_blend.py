from __future__ import annotations

import math

import pytest

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.estimators import blend_pairs, blend_top_two
from betdash.models.trainer import Trainer


def _pairs(probs: list[float], actuals: list[int], uids: list[str]):
    return [
        (prob, actual, {"event_uid": uid})
        for prob, actual, uid in zip(probs, actuals, uids, strict=False)
    ]


def test_blend_pairs_averages_only_common_rows():
    left = _pairs([0.9, 0.2], [1, 0], ["a", "b"])
    right = _pairs([0.7], [1], ["a"])

    blended = blend_pairs(left, right)

    assert blended == [(pytest.approx(0.8), 1, {"event_uid": "a"})]


def test_blend_top_two_picks_best_two_and_averages():
    good = _pairs([0.9, 0.1], [1, 0], ["a", "b"])
    second = _pairs([0.7, 0.3], [1, 0], ["a", "b"])
    weak = _pairs([0.6, 0.4], [1, 0], ["a", "b"])

    blend = blend_top_two({"good": good, "second": second, "weak": weak})

    assert blend is not None
    assert blend["components"] == ["good", "second"]
    assert blend["n"] == 2
    assert blend["log_loss"] == pytest.approx(-math.log(0.8))


def test_blend_top_two_ignores_backends_below_min_samples():
    strong = _pairs([0.9, 0.1], [1, 0], ["a", "b"])
    tiny = _pairs([0.5], [1], ["a"])

    assert blend_top_two({"strong": strong, "tiny": tiny}, min_samples=2) is None


def test_blend_top_two_requires_two_backends():
    assert blend_top_two({"only": _pairs([0.9], [1], ["a"])}) is None


def test_blend_top_two_returns_none_without_common_rows():
    left = _pairs([0.5], [1], ["a"])
    right = _pairs([0.6], [1], ["b"])

    assert blend_top_two({"left": left, "right": right}) is None


def test_trainer_refits_blend_from_stored_components_without_comparison(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    trainer = Trainer(
        Repository(str(tmp_path / "blend.sqlite")),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="auto"),
    )
    trainer._state["blend_components"] = ["hist_gb", "logreg"]
    rows = [
        {"event_uid": "e1", "features": {"x": 1.0}, "actual": 0},
        {"event_uid": "e2", "features": {"x": 0.0}, "actual": 1},
    ]
    calls: list[str] = []

    def fake_fit(name, X, y, **kwargs):
        calls.append(name)
        return name

    monkeypatch.setattr(trainer_module, "fit_backend", fake_fit)

    fitted = trainer._fit_model(rows, skip_comparison=True, preferred_backend="blend_top2")

    assert fitted["type"] == "blend_top2"
    assert calls == ["hist_gb", "logreg"]
    assert trainer._state["blend_components"] == ["hist_gb", "logreg"]


def test_trainer_selects_blend_candidate_and_averages_predictions(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    trainer = Trainer(
        Repository(str(tmp_path / "blend.sqlite")),
        Settings(
            checkpoint_dir=str(tmp_path / "ckpt"),
            model_backend="auto",
            enable_tabpfn=False,
        ),
    )
    uids = [f"e{i}" for i in range(200)]
    actuals = [i % 2 for i in range(200)]
    rows = [
        {"event_uid": uid, "features": {"x": float(actual)}, "actual": actual}
        for uid, actual in zip(uids, actuals, strict=False)
    ]
    # Both single backends are confidently wrong on every other row; their
    # average is much better than either of them.
    monkeypatch.setattr(
        trainer_module,
        "collect_backend_oof",
        lambda rows, names, window=5, embargo=None, **kwargs: {
            "hist_gb": _pairs([0.99] * 200, actuals, uids),
            "logreg": _pairs([0.01] * 200, actuals, uids),
        },
    )
    monkeypatch.setattr(
        trainer_module,
        "compare_backends_by_simulation",
        lambda *args, **kwargs: {},
    )
    monkeypatch.setattr(
        trainer_module,
        "fit_backend",
        lambda name, X, y, **kwargs: name,
    )
    monkeypatch.setattr(
        trainer_module,
        "predict_backend",
        lambda model, vector: 0.8 if model == "hist_gb" else 0.4,
    )

    fitted = trainer._fit_model(rows)

    assert fitted["type"] == "blend_top2"
    assert trainer._state["model_backend"] == "blend_top2"
    assert trainer._predict_with_model(fitted, {}) == pytest.approx(0.6)


def test_trainer_falls_back_when_blend_component_fails(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    trainer = Trainer(
        Repository(str(tmp_path / "blend.sqlite")),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="blend_top2"),
    )
    trainer._state["blend_components"] = ["hist_gb"]
    rows = [
        {"event_uid": "e1", "features": {"x": 1.0}, "actual": 0},
        {"event_uid": "e2", "features": {"x": 0.0}, "actual": 1},
    ]

    def fake_fit(name, X, y, **kwargs):
        if name == "hist_gb":
            raise RuntimeError("component down")
        return name

    monkeypatch.setattr(trainer_module, "fit_backend", fake_fit)

    fitted = trainer._fit_model(rows)

    assert fitted["type"] == "logreg"


def test_trainer_falls_back_when_blend_has_fewer_than_two_components(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    trainer = Trainer(
        Repository(str(tmp_path / "blend.sqlite")),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="blend_top2"),
    )
    trainer._state["blend_components"] = ["logreg"]
    rows = [
        {"event_uid": "e1", "features": {"x": 1.0}, "actual": 0},
        {"event_uid": "e2", "features": {"x": 0.0}, "actual": 1},
    ]
    monkeypatch.setattr(trainer_module, "fit_backend", lambda name, X, y, **kwargs: name)

    fitted = trainer._fit_model(rows)

    assert fitted["type"] == "logreg"


def test_fit_model_returns_none_when_every_candidate_fails(tmp_path, monkeypatch):
    import betdash.models.trainer as trainer_module

    trainer = Trainer(
        Repository(str(tmp_path / "blend.sqlite")),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), model_backend="hist_gb"),
    )
    rows = [
        {"event_uid": "e1", "features": {"x": 1.0}, "actual": 0},
        {"event_uid": "e2", "features": {"x": 0.0}, "actual": 1},
    ]
    monkeypatch.setattr(
        trainer_module,
        "fit_backend",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("all backends down")),
    )

    assert trainer._fit_model(rows) is None
    assert trainer._state["model_backend"] is None
    assert trainer._state["backend_selection"]["fallback_reason"] == "all_candidates_failed"
