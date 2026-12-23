"""Pluggable model backends with dependency-free built-ins."""

from __future__ import annotations

import importlib.util
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import numpy as np
from sklearn.linear_model import LogisticRegression

from betdash.models.trainer_helpers import walk_forward_windows

logger = logging.getLogger(__name__)

BackendName = Literal["logreg", "hist_gb", "xgboost", "lightgbm", "catboost", "tabpfn"]

_TABPFN_VERSIONS = {
    "v3.5": "V3_5",
    "v3_5": "V3_5",
    "v3.5-fast": "V3_5_FAST",
    "v3.5_fast": "V3_5_FAST",
    "v3_5_fast": "V3_5_FAST",
}


def _tabpfn_version(name: str) -> Any:
    from tabpfn.constants import ModelVersion

    attr = _TABPFN_VERSIONS.get(name.strip().lower())
    if attr is None:
        raise ValueError(f"unknown tabpfn version: {name}")
    return getattr(ModelVersion, attr)


_EPS = 1e-12


def available_backends() -> list[BackendName]:
    """Return backends whose dependencies are importable in this environment."""
    names: list[BackendName] = ["logreg", "hist_gb"]
    try:
        if importlib.util.find_spec("xgboost") is not None:
            names.append("xgboost")
    except (ImportError, ValueError):
        pass
    try:
        if importlib.util.find_spec("lightgbm") is not None:
            names.append("lightgbm")
    except (ImportError, ValueError):
        pass
    try:
        if importlib.util.find_spec("catboost") is not None:
            names.append("catboost")
    except (ImportError, ValueError):
        pass
    try:
        if importlib.util.find_spec("tabpfn") is not None:
            names.append("tabpfn")
    except (ImportError, ValueError):
        pass
    return names


def _constant_model(y: list[int]) -> dict[str, Any]:
    return {"type": "constant", "p": sum(int(v) for v in y) / len(y)}


def _tuned_overrides(name: str, params: dict[str, Any] | None) -> dict[str, Any]:
    """Whitelisted hyperparameter overrides for a tunable backend.

    ``params=None`` means "use the tuned file if present"; an explicit dict
    (including ``{}``) replaces it, so a caller can force stock defaults.
    """
    from betdash.models.backend_tuning import PARAM_WHITELIST, current_backend_params

    tuned = params if params is not None else current_backend_params(name)
    allowed = PARAM_WHITELIST.get(name, frozenset())
    return {
        str(key): value
        for key, value in (tuned or {}).items()
        if str(key) in allowed and isinstance(value, (int, float)) and not isinstance(value, bool)
    }


def fit_backend(
    name: BackendName,
    X: list[list[float]],
    y: list[int],
    *,
    model_path: str | None = None,
    model_version: str = "v3.5-fast",
    params: dict[str, Any] | None = None,
) -> Any:
    """Fit a backend on a numeric matrix and binary targets."""
    targets = [int(value) for value in y]
    if not targets or len(set(targets)) < 2:
        return _constant_model(targets or [0])
    if name == "logreg":
        # Logistic regression on raw numeric features often fails to converge
        # within the iteration budget (sklearn logs ConvergenceWarning). Scale
        # first so lbfgs converges quickly and reliably.
        from sklearn.pipeline import Pipeline
        from sklearn.preprocessing import StandardScaler

        return Pipeline(
            [
                ("scale", StandardScaler()),
                ("model", LogisticRegression(max_iter=1000)),
            ]
        ).fit(X, targets)
    if name == "hist_gb":
        from sklearn.ensemble import HistGradientBoostingClassifier

        settings: dict[str, Any] = {
            "max_iter": 30,
            "max_leaf_nodes": 7,
            "learning_rate": 0.1,
            "random_state": 0,
        }
        settings.update(_tuned_overrides(name, params))
        return HistGradientBoostingClassifier(**settings).fit(X, targets)
    if name == "xgboost":
        if "xgboost" not in available_backends():
            raise RuntimeError("xgboost is not installed")
        from xgboost import XGBClassifier

        settings = {
            "n_estimators": 100,
            "max_depth": 3,
            "learning_rate": 0.05,
            "subsample": 0.8,
            "colsample_bytree": 0.8,
            "min_child_weight": 3.0,
            "reg_lambda": 1.0,
            "eval_metric": "logloss",
            "verbosity": 0,
            "random_state": 0,
            "device": "cuda",
            "tree_method": "hist",
        }
        settings.update(_tuned_overrides(name, params))
        try:
            return XGBClassifier(**settings).fit(X, targets)
        except Exception:
            settings.pop("device", None)
            return XGBClassifier(**settings).fit(X, targets)
    if name == "lightgbm":
        if "lightgbm" not in available_backends():
            raise RuntimeError("lightgbm is not installed")
        from lightgbm import LGBMClassifier

        settings = {
            "n_estimators": 50,
            "num_leaves": 7,
            "min_child_samples": 20,
            "learning_rate": 0.05,
            "subsample": 0.8,
            "colsample_bytree": 0.8,
            "reg_lambda": 1.0,
            "verbose": -1,
            "n_jobs": 1,
            "random_state": 0,
            "device": "cuda",
        }
        settings.update(_tuned_overrides(name, params))
        try:
            return LGBMClassifier(**settings).fit(np.asarray(X, dtype=float), targets)
        except Exception:
            settings.pop("device", None)
            return LGBMClassifier(**settings).fit(np.asarray(X, dtype=float), targets)
    if name == "catboost":
        if "catboost" not in available_backends():
            raise RuntimeError("catboost is not installed")
        from catboost import CatBoostClassifier

        settings = {
            "iterations": 200,
            "depth": 4,
            "learning_rate": 0.05,
            "loss_function": "Logloss",
            "verbose": False,
            "random_seed": 0,
            "allow_writing_files": False,
        }
        settings.update(_tuned_overrides(name, params))
        return CatBoostClassifier(**settings).fit(np.asarray(X, dtype=float), targets)
    if name == "tabpfn":
        if "tabpfn" not in available_backends():
            raise RuntimeError("tabpfn is not installed")
        import torch
        from tabpfn import TabPFNClassifier

        classifier = TabPFNClassifier.create_default_for_version(
            _tabpfn_version(model_version),
            model_path=model_path or "auto",
            device="cuda" if torch.cuda.is_available() else "cpu",
        )
        classifier.fit(X, targets)
        return classifier
    raise ValueError(f"unknown backend: {name}")


def predict_backend(model: Any, vector: list[float]) -> float:
    """Return P(class 1) for a fitted backend."""
    if isinstance(model, dict) and model.get("type") == "constant":
        return float(model["p"])
    estimator: Any = model
    row = [vector]
    probabilities = estimator.predict_proba(row)[0]
    classes = list(getattr(estimator, "classes_", [0, 1]))
    try:
        index = classes.index(1)
    except ValueError:
        index = len(classes) - 1
    return float(probabilities[index])


def _row_time(row: dict[str, Any]) -> datetime:
    raw = row.get("event_start_at") or row.get("observed_at")
    text = str(raw or "").replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _feature_names(rows: list[dict[str, Any]]) -> list[str]:
    names: set[str] = set()
    for row in rows:
        features = row.get("features") or {}
        if isinstance(features, dict):
            names.update(str(k) for k in features.keys())
    return sorted(names)


def _vector(row: dict[str, Any], feature_names: list[str] | None = None) -> list[float]:
    features = row.get("features") or {}
    if isinstance(features, dict):
        if feature_names is None:
            feature_names = sorted(str(k) for k in features.keys())
        values = [features.get(name, 0.0) for name in feature_names]
    else:
        values = list(features)
    out: list[float] = []
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = 0.0
        out.append(number if math.isfinite(number) else 0.0)
    return out or [0.0]


def _scores(pairs: list[tuple[float, int]]) -> dict[str, float]:
    if not pairs:
        return {"n": 0, "brier": math.nan, "log_loss": math.nan}
    brier = 0.0
    loss = 0.0
    for raw_prob, actual in pairs:
        p = min(1.0 - _EPS, max(_EPS, float(raw_prob)))
        brier += (p - actual) ** 2
        loss += -(math.log(p) if actual == 1 else math.log(1.0 - p))
    n = len(pairs)
    return {"n": n, "brier": brier / n, "log_loss": loss / n}


def collect_backend_oof(
    rows: list[dict[str, Any]],
    names: list[BackendName],
    window: int = 5,
    embargo: timedelta = timedelta(0),
    *,
    min_train_rows: int = 0,
) -> dict[str, list[tuple[float, int, dict[str, Any]]]]:
    """Collect chronological OOF predictions per backend."""
    usable: list[BackendName] = [name for name in names if name in available_backends()]
    predictions: dict[str, list[tuple[float, int, dict[str, Any]]]] = {name: [] for name in usable}
    ordered = sorted(rows, key=_row_time)
    for train_rows, test_rows in walk_forward_windows(
        ordered, window, embargo, _row_time, min_train_rows=min_train_rows
    ):
        feature_names = _feature_names(train_rows)
        X_train = [_vector(row, feature_names) for row in train_rows]
        y_train = [int(row.get("actual") or 0) for row in train_rows]
        for name in usable:
            try:
                model = fit_backend(name, X_train, y_train)
            except Exception:
                logger.debug("estimators: failed to fit %s", name, exc_info=True)
                continue
            for row in test_rows:
                probability = predict_backend(model, _vector(row, feature_names))
                predictions[name].append((probability, int(row.get("actual") or 0), row))
    return predictions


def collect_backend_holdout(
    train_rows: list[dict[str, Any]],
    holdout_rows: list[dict[str, Any]],
    names: list[BackendName],
    *,
    model_path: str | None = None,
    model_version: str = "v3.5-fast",
) -> dict[str, list[tuple[float, int, dict[str, Any]]]]:
    """Fit each backend on the pre-holdout rows and predict the holdout.

    The holdout rows never participate in fitting; this is the honest A/B
    input for backend enablement decisions.
    """
    usable: list[BackendName] = [name for name in names if name in available_backends()]
    predictions: dict[str, list[tuple[float, int, dict[str, Any]]]] = {name: [] for name in usable}
    if not train_rows or not holdout_rows:
        return predictions
    feature_names = _feature_names(train_rows)
    X_train = [_vector(row, feature_names) for row in train_rows]
    y_train = [int(row.get("actual") or 0) for row in train_rows]
    for name in usable:
        try:
            model = fit_backend(
                name,
                X_train,
                y_train,
                model_path=model_path if name == "tabpfn" else None,
                model_version=model_version,
            )
        except Exception:
            logger.debug("estimators: failed to fit %s on holdout train", name, exc_info=True)
            continue
        for row in holdout_rows:
            probability = predict_backend(model, _vector(row, feature_names))
            predictions[name].append((probability, int(row.get("actual") or 0), row))
    return predictions


def _pair_map(
    pairs: list[tuple[float, int, dict[str, Any]]], name: str
) -> dict[str, tuple[float, int, dict[str, Any]]]:
    indexed: dict[str, tuple[float, int, dict[str, Any]]] = {}
    for index, (prob, actual, row) in enumerate(pairs):
        key = str((row or {}).get("event_uid") or f"{name}:{index}")
        indexed[key] = (float(prob), int(actual), row)
    return indexed


def blend_pairs(
    left: list[tuple[float, int, dict[str, Any]]],
    right: list[tuple[float, int, dict[str, Any]]],
) -> list[tuple[float, int, dict[str, Any]]]:
    """Equal-weight blend of two prediction lists on their common rows."""
    left_map = _pair_map(left, "left")
    right_map = _pair_map(right, "right")
    blended: list[tuple[float, int, dict[str, Any]]] = []
    for key, (left_prob, actual, row) in left_map.items():
        if key not in right_map:
            continue
        right_prob, right_actual, _ = right_map[key]
        if actual != right_actual:
            continue
        blended.append(((left_prob + right_prob) / 2.0, actual, row))
    return blended


def score_has_value(value: object) -> bool:
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return math.isfinite(v)


def blend_top_two(
    oof_by_backend: dict[str, list[tuple[float, int, dict[str, Any]]]],
    min_samples: int = 1,
) -> dict[str, Any] | None:
    """Score an equal-weight blend of the two best backends on common rows."""
    minimum = max(1, int(min_samples))
    scored = {
        name: _scores([(p, actual) for p, actual, _ in pairs])
        for name, pairs in oof_by_backend.items()
        if len(pairs) >= minimum
    }
    # NaN/empty backends sort last instead of poisoning the ranking.
    ranked = sorted(
        scored,
        key=lambda name: (
            float(scored[name]["log_loss"])
            if score_has_value(scored[name]["log_loss"])
            else math.inf,
            -int(scored[name]["n"]),
            name,
        ),
    )
    ranked = [name for name in ranked if score_has_value(scored[name]["log_loss"])]
    if len(ranked) < 2:
        return None
    components = ranked[:2]
    blended = blend_pairs(oof_by_backend[components[0]], oof_by_backend[components[1]])
    if not blended:
        return None
    scores = _scores([(p, actual) for p, actual, _ in blended])
    return {**scores, "components": components}


def compare_backends(
    rows: list[dict[str, Any]],
    names: list[BackendName],
    window: int = 5,
    embargo: timedelta = timedelta(0),
) -> dict[str, dict[str, float]]:
    """Compare backends on chronological walk-forward folds.

    Callers using this for model selection must pass pre-holdout rows only;
    the time holdout is reserved for reporting
    (see :func:`betdash.analytics.holdout.time_holdout`).
    """
    oof = collect_backend_oof(rows, names, window, embargo)
    return {name: _scores([(p, actual) for p, actual, _ in pairs]) for name, pairs in oof.items()}


def scores_by_year(
    oof_by_backend: dict[str, list[tuple[float, int, dict[str, Any]]]],
) -> dict[str, dict[int, dict[str, float]]]:
    """Score each backend separately per event year.

    Aggregate OOF scores hide regime shifts: a backend can win overall and
    lose in the most recent season (the "volatile overachiever" pattern).
    """
    report: dict[str, dict[int, dict[str, float]]] = {}
    for name, pairs in oof_by_backend.items():
        grouped: dict[int, list[tuple[float, int]]] = {}
        for probability, actual, row in pairs:
            year = _row_time(row or {}).year
            grouped.setdefault(year, []).append((probability, actual))
        report[name] = {year: _scores(items) for year, items in sorted(grouped.items())}
    return report
