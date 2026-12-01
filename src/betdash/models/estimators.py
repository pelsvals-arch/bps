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

BackendName = Literal["logreg", "hist_gb", "catboost", "xgboost", "lightgbm", "tabpfn_v2"]
_EPS = 1e-12


def available_backends() -> list[BackendName]:
    """Return backends whose dependencies are importable in this environment."""
    names: list[BackendName] = ["logreg", "hist_gb"]
    try:
        if importlib.util.find_spec("catboost") is not None:
            names.append("catboost")
    except (ImportError, ValueError):
        pass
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
        if importlib.util.find_spec("tabpfn") is not None:
            names.append("tabpfn_v2")
    except (ImportError, ValueError):
        pass
    return names


def _constant_model(y: list[int]) -> dict[str, Any]:
    return {"type": "constant", "p": sum(int(v) for v in y) / len(y)}


def fit_backend(
    name: BackendName,
    X: list[list[float]],
    y: list[int],
    *,
    model_path: str | None = None,
) -> Any:
    """Fit a backend on a numeric matrix and binary targets."""
    targets = [int(value) for value in y]
    if not targets or len(set(targets)) < 2:
        return _constant_model(targets or [0])
    if name == "logreg":
        return LogisticRegression(max_iter=500).fit(X, targets)
    if name == "hist_gb":
        from sklearn.ensemble import HistGradientBoostingClassifier

        return HistGradientBoostingClassifier(
            max_iter=30,
            max_leaf_nodes=7,
            learning_rate=0.1,
            random_state=0,
        ).fit(X, targets)
    if name == "catboost":
        if "catboost" not in available_backends():
            raise RuntimeError("catboost is not installed")
        from catboost import CatBoostClassifier

        return CatBoostClassifier(
            iterations=5,
            depth=3,
            loss_function="Logloss",
            verbose=False,
            allow_writing_files=False,
            random_seed=0,
        ).fit(X, targets)
    if name == "xgboost":
        if "xgboost" not in available_backends():
            raise RuntimeError("xgboost is not installed")
        from xgboost import XGBClassifier

        return XGBClassifier(
            n_estimators=5,
            max_depth=3,
            eval_metric="logloss",
            verbosity=0,
            random_state=0,
        ).fit(X, targets)
    if name == "lightgbm":
        if "lightgbm" not in available_backends():
            raise RuntimeError("lightgbm is not installed")
        from lightgbm import LGBMClassifier

        return LGBMClassifier(
            n_estimators=50,
            num_leaves=7,
            min_child_samples=20,
            learning_rate=0.05,
            verbose=-1,
            n_jobs=1,
            random_state=0,
        ).fit(np.asarray(X, dtype=float), targets)
    if name == "tabpfn_v2":
        if "tabpfn_v2" not in available_backends():
            raise RuntimeError("tabpfn is not installed")
        import torch
        from tabpfn import TabPFNClassifier
        from tabpfn.constants import ModelVersion

        classifier = TabPFNClassifier.create_default_for_version(
            ModelVersion.V2,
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


def compare_backends(
    rows: list[dict[str, Any]],
    names: list[BackendName],
    window: int = 5,
) -> dict[str, dict[str, float]]:
    """Compare backends on chronological walk-forward folds."""
    usable: list[BackendName] = [name for name in names if name in available_backends()]
    predictions: dict[str, list[tuple[float, int]]] = {name: [] for name in usable}
    ordered = sorted(rows, key=_row_time)
    for train_rows, test_rows in walk_forward_windows(ordered, window, timedelta(0), _row_time):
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
                predictions[name].append((probability, int(row.get("actual") or 0)))
    return {name: _scores(pairs) for name, pairs in predictions.items()}
