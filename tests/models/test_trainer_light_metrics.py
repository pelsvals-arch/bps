"""Tests for hot-contour metric helpers: cheap OOF and feature importance."""

from __future__ import annotations

import math

from betdash.models.trainer import Trainer


def _row(actual: object, **features: object) -> dict:
    return {"actual": actual, "features": features}


class _FakeModel:
    """Minimal estimator stand-in with optional coef/importance/pipeline steps."""

    def __init__(self, *, coef=None, fi=None, steps=None):
        if coef is not None:
            self.coef_ = coef
        if fi is not None:
            self.feature_importances_ = fi
        if steps is not None:
            self.named_steps = steps


class TestCheapOofMetrics:
    def test_empty_rows_reports_none(self):
        metrics = Trainer._cheap_oof_metrics([])
        assert metrics["oof_samples"] == 0
        for key in (
            "oof_elo_brier",
            "oof_elo_log_loss",
            "oof_elo_hit_rate",
            "oof_glicko_brier",
            "oof_glicko_log_loss",
            "oof_glicko_hit_rate",
        ):
            assert metrics[key] is None

    def test_ignores_rows_without_binary_actual(self):
        metrics = Trainer._cheap_oof_metrics(
            [_row(None, elo_p1=0.7), _row(2, elo_p1=0.7), _row("1", elo_p1=0.7)]
        )
        assert metrics["oof_samples"] == 0

    def test_scores_elo_probabilities(self):
        metrics = Trainer._cheap_oof_metrics(
            [
                _row(1, elo_p1=0.75),
                _row(0, elo_p1=0.25),
            ]
        )
        assert metrics["oof_samples"] == 2
        assert metrics["oof_elo_brier"] == 0.0625
        assert metrics["oof_elo_log_loss"] == round(-math.log(0.75), 6)
        assert metrics["oof_elo_hit_rate"] == 1.0

    def test_scores_glicko_separately(self):
        metrics = Trainer._cheap_oof_metrics([_row(1, glicko_p1=0.9)])
        assert metrics["oof_glicko_brier"] == round((0.9 - 1) ** 2, 6)
        # Elo is absent for the row, so it scores the neutral 0.5 fallback.
        assert metrics["oof_elo_brier"] == 0.25

    def test_limit_keeps_only_recent_rows(self):
        rows = [
            _row(1, elo_p1=0.6),
            _row(0, elo_p1=0.4),
            _row(1, elo_p1=0.8),
        ]
        metrics = Trainer._cheap_oof_metrics(rows, limit=1)
        assert metrics["oof_samples"] == 1
        assert metrics["oof_elo_brier"] == round((0.8 - 1) ** 2, 6)
        assert metrics["oof_elo_log_loss"] == round(-math.log(0.8), 6)

    def test_non_finite_and_missing_probabilities_fall_back_to_half(self):
        metrics = Trainer._cheap_oof_metrics(
            [
                _row(1, elo_p1=float("nan")),
                _row(1),
                _row(1, elo_p1="broken"),
            ]
        )
        assert metrics["oof_samples"] == 3
        assert metrics["oof_elo_brier"] == 0.25
        assert metrics["oof_elo_log_loss"] == round(math.log(2), 6)
        assert metrics["oof_elo_hit_rate"] == 1.0

    def test_none_features_dict_does_not_crash(self):
        metrics = Trainer._cheap_oof_metrics([{"actual": 1, "features": None}])
        assert metrics["oof_samples"] == 1
        assert metrics["oof_elo_brier"] == 0.25

    def test_probabilities_are_clamped_away_from_zero_and_one(self):
        metrics = Trainer._cheap_oof_metrics([_row(0, elo_p1=1.0)])
        assert metrics["oof_elo_log_loss"] == round(-math.log(1e-6), 6)


class TestFeatureImportance:
    def test_non_dict_returns_empty(self):
        assert Trainer._feature_importance(None) == {}
        assert Trainer._feature_importance([1, 2]) == {}

    def test_missing_model_or_features_returns_empty(self):
        assert Trainer._feature_importance({"features": ["a"]}) == {}
        assert (
            Trainer._feature_importance({"model": _FakeModel(coef=[[0.1]]), "features": []}) == {}
        )

    def test_pipeline_coefficients_are_ranked(self):
        pipeline = _FakeModel(
            steps={"scaler": object(), "model": _FakeModel(coef=[[0.1, 0.9, 0.5]])}
        )
        result = Trainer._feature_importance(
            {"type": "logreg", "model": pipeline, "features": ["a", "b", "c"]}
        )
        assert result["top_features"] == ["b", "c", "a"]
        assert result["top_feature_importance"] == [0.9, 0.5, 0.1]

    def test_tree_importances_are_used(self):
        model = _FakeModel(fi=[0.2, 0.8])
        result = Trainer._feature_importance(
            {"type": "logreg", "model": model, "features": ["a", "b"]}
        )
        assert result["top_features"] == ["b", "a"]

    def test_tree_backend_stored_as_logreg_still_reports_importance(self):
        # Regression: the type label is "logreg" for every ML backend, so the
        # helper must fall back to feature_importances_ when coef_ is absent.
        model = _FakeModel(fi=[0.3, 0.7])
        result = Trainer._feature_importance(
            {"type": "logreg", "model": model, "features": ["a", "b"]}
        )
        assert result == {"top_features": ["b", "a"], "top_feature_importance": [0.7, 0.3]}

    def test_length_mismatch_returns_empty(self):
        model = _FakeModel(coef=[[0.1, 0.2]])
        assert Trainer._feature_importance({"model": model, "features": ["a"]}) == {}

    def test_importance_list_is_capped_at_ten(self):
        names = [f"f{i}" for i in range(15)]
        model = _FakeModel(fi=[float(i) for i in range(15)])
        result = Trainer._feature_importance({"model": model, "features": names})
        assert len(result["top_features"]) == 10
        assert result["top_features"][0] == "f14"

    def test_constant_backend_returns_empty(self):
        assert Trainer._feature_importance({"type": "constant", "p": 0.5, "features": ["a"]}) == {}
