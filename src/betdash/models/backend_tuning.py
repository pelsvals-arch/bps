"""Tune backend hyperparameters against walk-forward OOF scores.

The built-in backend defaults are deliberately tiny so the worker loop stays
cheap. That leaves accuracy on the table for the heavy path: the maintenance
job can explore a small, bounded grid on the selection rows and persist the
winner to ``data/backend_tuning.json``. ``fit_backend`` then picks the tuned
params up automatically, so every later fit uses them.

The grid is evaluated with the same chronological walk-forward folds as
``estimators.compare_backends``: no row is ever scored by a model that saw it.
"""

from __future__ import annotations

import fcntl
import json
import logging
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from betdash.models.estimators import (
    _feature_names,
    _row_time,
    _scores,
    _vector,
    fit_backend,
    predict_backend,
)
from betdash.models.trainer_helpers import walk_forward_windows

logger = logging.getLogger(__name__)

TUNING_FILENAME = "backend_tuning.json"
ENV_VAR = "BETDASH_BACKEND_TUNING"

# Keys each backend accepts as overrides. Anything else in a stored config is
# dropped, so a hand-edited file cannot inject random_state/blogging switches.
PARAM_WHITELIST: dict[str, frozenset[str]] = {
    "hist_gb": frozenset(
        {"max_iter", "max_leaf_nodes", "learning_rate", "min_samples_leaf", "l2_regularization"}
    ),
    "xgboost": frozenset(
        {
            "n_estimators",
            "max_depth",
            "learning_rate",
            "subsample",
            "colsample_bytree",
            "min_child_weight",
        }
    ),
    "lightgbm": frozenset(
        {
            "n_estimators",
            "num_leaves",
            "learning_rate",
            "min_child_samples",
            "subsample",
            "colsample_bytree",
        }
    ),
    "catboost": frozenset(
        {"iterations", "depth", "learning_rate", "l2_leaf_reg", "subsample", "min_data_in_leaf"}
    ),
}

DEFAULT_GRIDS: dict[str, list[dict[str, Any]]] = {
    "hist_gb": [
        {"max_iter": 60, "max_leaf_nodes": 15, "learning_rate": 0.1},
        {"max_iter": 120, "max_leaf_nodes": 31, "learning_rate": 0.05},
        {"max_iter": 100, "max_leaf_nodes": 7, "learning_rate": 0.1, "min_samples_leaf": 40},
    ],
    "xgboost": [
        {"n_estimators": 40, "max_depth": 3, "learning_rate": 0.1},
        {
            "n_estimators": 120,
            "max_depth": 4,
            "learning_rate": 0.05,
            "subsample": 0.8,
            "colsample_bytree": 0.8,
        },
        {"n_estimators": 60, "max_depth": 2, "learning_rate": 0.1, "min_child_weight": 3},
    ],
    "lightgbm": [
        {"n_estimators": 100, "num_leaves": 15, "learning_rate": 0.05},
        {
            "n_estimators": 200,
            "num_leaves": 31,
            "learning_rate": 0.03,
            "min_child_samples": 40,
        },
        {"n_estimators": 60, "num_leaves": 7, "learning_rate": 0.1},
    ],
    "catboost": [
        {"iterations": 200, "depth": 4, "learning_rate": 0.05, "l2_leaf_reg": 3.0},
        {"iterations": 400, "depth": 5, "learning_rate": 0.03, "l2_leaf_reg": 5.0},
        {"iterations": 150, "depth": 3, "learning_rate": 0.08, "l2_leaf_reg": 6.0},
    ],
}

_CACHE: dict[str, tuple[int, int, dict[str, Any] | None]] = {}


def tuning_path(path: str | Path | None = None) -> Path:
    """Resolve the tuning file path (explicit, then env, then ``data/``)."""
    raw = path or os.environ.get(ENV_VAR) or f"data/{TUNING_FILENAME}"
    resolved = Path(raw).expanduser()
    if not resolved.is_absolute():
        resolved = _project_root() / resolved
    return resolved


def _project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _collect_pairs(
    rows: list[dict[str, Any]],
    backend: str,
    params: dict[str, Any] | None,
    window: int,
    embargo: timedelta | None,
) -> list[tuple[float, int, dict[str, Any]]]:
    """Walk-forward OOF predictions for one backend/config."""
    ordered = sorted(rows, key=_row_time)
    pairs: list[tuple[float, int, dict[str, Any]]] = []
    for train_rows, test_rows in walk_forward_windows(
        ordered, window, embargo or timedelta(0), _row_time
    ):
        feature_names = _feature_names(train_rows)
        X_train = [_vector(row, feature_names) for row in train_rows]
        y_train = [int(row.get("actual") or 0) for row in train_rows]
        try:
            model = fit_backend(backend, X_train, y_train, params=params)  # type: ignore[arg-type]
        except Exception:
            logger.warning("tuning: backend %s failed to fit", backend, exc_info=True)
            continue
        for row in test_rows:
            probability = predict_backend(model, _vector(row, feature_names))
            pairs.append((probability, int(row.get("actual") or 0), row))
    return pairs


def evaluate_config(
    rows: list[dict[str, Any]],
    backend: str,
    params: dict[str, Any] | None = None,
    *,
    window: int = 5,
    embargo: timedelta | None = timedelta(0),
) -> dict[str, float]:
    """Score one backend configuration on OOF folds."""
    if not rows:
        raise ValueError("no rows to evaluate")
    pairs = _collect_pairs(rows, str(backend), params, int(window), embargo)
    return _scores([(probability, actual) for probability, actual, _row in pairs])


def tune_backend(
    rows: list[dict[str, Any]],
    backend: str,
    *,
    grid: list[dict[str, Any]] | None = None,
    window: int = 5,
    embargo: timedelta | None = timedelta(0),
    max_configs: int | None = None,
    min_samples: int = 1,
) -> dict[str, Any]:
    """Evaluate a grid on OOF folds and return the best-scoring config.

    Ranking uses log loss (the same criterion as backend selection), with Brier
    as the tie-break. ``baseline`` scores the current built-in defaults so the
    report shows whether tuning actually helped.
    """
    if not rows:
        raise ValueError("no rows to tune on")
    backend = str(backend)
    if grid is not None:
        if not grid:
            raise ValueError(f"no configs to evaluate for backend: {backend}")
        candidates = grid
    else:
        candidates = DEFAULT_GRIDS.get(backend)
        if not candidates:
            raise ValueError(f"no default grid for backend: {backend}")
    minimum = max(1, int(min_samples))
    configs: list[dict[str, Any]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict) or not candidate:
            raise ValueError("each config must be a non-empty dict")
        unknown = set(candidate) - PARAM_WHITELIST.get(backend, frozenset())
        if unknown:
            logger.warning(
                "tuning: dropping unsupported params for %s: %s", backend, sorted(unknown)
            )
        cleaned = {key: value for key, value in candidate.items() if key not in unknown}
        if cleaned and cleaned not in configs:
            configs.append(cleaned)
    if max_configs is not None:
        if int(max_configs) < 1:
            raise ValueError("max_configs must be >= 1")
        configs = configs[: int(max_configs)]
    if not configs:
        raise ValueError(f"no configs to evaluate for backend: {backend}")

    baseline = evaluate_config(rows, backend, {}, window=window, embargo=embargo)
    leaderboard: list[dict[str, Any]] = []
    for params in configs:
        scores = evaluate_config(rows, backend, params, window=window, embargo=embargo)
        if int(scores.get("n") or 0) < minimum:
            continue
        leaderboard.append({"params": dict(params), **scores})
    leaderboard.sort(
        key=lambda row: (
            float(row["log_loss"]) if math.isfinite(float(row["log_loss"])) else math.inf,
            float(row["brier"]) if math.isfinite(float(row["brier"])) else math.inf,
            -int(row.get("n") or 0),
        )
    )
    best = leaderboard[0] if leaderboard else None
    improvement = None
    if best is not None and math.isfinite(float(baseline.get("log_loss", math.nan))):
        improvement = float(baseline["log_loss"]) - float(best["log_loss"])
    return {
        "backend": backend,
        "tuned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rows": len(rows),
        "window": int(window),
        "baseline": baseline,
        "best": best,
        "improvement": improvement,
        "evaluated": len(leaderboard),
        "leaderboard": leaderboard,
    }


def save_backend_tuning(report: dict[str, Any], path: str | Path | None = None) -> Path:
    """Persist a tuning report atomically, serialized against concurrent writers."""
    target = tuning_path(path)
    _validate_report(report)
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(target.name + ".lock")
    with lock_path.open("a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            temporary = target.with_suffix(target.suffix + ".tmp")
            payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            try:
                temporary.write_text(payload, encoding="utf-8")
                os.replace(temporary, target)
            finally:
                if temporary.exists():
                    temporary.unlink(missing_ok=True)
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    _CACHE.pop(str(target), None)
    return target


def load_backend_tuning(path: str | Path | None = None) -> dict[str, Any] | None:
    """Read and validate a tuning report; ``None`` when absent or invalid."""
    target = tuning_path(path)
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    try:
        _validate_report(payload)
    except ValueError as exc:
        logger.warning("tuning: ignoring invalid %s: %s", target, exc)
        return None
    return payload


def current_backend_params(backend: str, path: str | Path | None = None) -> dict[str, Any] | None:
    """Return whitelisted tuned params for ``backend``, cached by mtime/size."""
    target = tuning_path(path)
    try:
        stat = target.stat()
    except OSError:
        return None
    key = f"{backend}|{target}"
    cached = _CACHE.get(key)
    if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return dict(cached[2]) if cached[2] is not None else None
    report = load_backend_tuning(target)
    params: dict[str, Any] | None = None
    if report is not None and report.get("backend") == backend:
        raw = (report.get("best") or {}).get("params") or {}
        allowed = PARAM_WHITELIST.get(backend, frozenset())
        params = {
            str(name): value
            for name, value in raw.items()
            if str(name) in allowed
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        } or None
    _CACHE[key] = (stat.st_mtime_ns, stat.st_size, params)
    return dict(params) if params is not None else None


def reset_cache() -> None:
    """Clear the mtime cache (tests and long-lived processes)."""
    _CACHE.clear()


def _validate_report(payload: Any) -> None:
    if not isinstance(payload, dict):
        raise ValueError("report must be an object")
    backend = payload.get("backend")
    if not isinstance(backend, str) or backend not in PARAM_WHITELIST:
        raise ValueError(f"unknown backend: {backend!r}")
    best = payload.get("best")
    if not isinstance(best, dict):
        raise ValueError("missing best config")
    params = best.get("params")
    if not isinstance(params, dict):
        raise ValueError("missing best params")
    for name, value in params.items():
        if not isinstance(name, str):
            raise ValueError("param names must be strings")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"param {name} must be numeric")
