"""Pure helper functions extracted from trainer for modularity."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any


def _numeric_features(features: Mapping[str, Any]) -> dict[str, float]:
    """Keep only model-usable numeric features; context strings stay out."""
    out: dict[str, float] = {}
    for key, value in features.items():
        if isinstance(value, bool):
            continue
        if value is None:
            continue
        try:
            out[key] = float(value)
        except (TypeError, ValueError):
            continue
    return out


def real_market_blend_pairs(
    rows: list[tuple[float, int, dict[str, Any]]],
) -> list[tuple[float, float, int]]:
    """Keep only OOF rows backed by a real, finite market probability."""
    out: list[tuple[float, float, int]] = []
    for p, actual, row in rows:
        raw_market = row.get("market_p1")
        if raw_market is None:
            continue
        try:
            market_p = float(raw_market)
        except (TypeError, ValueError):
            continue
        if math.isfinite(market_p) and 0.0 < market_p < 1.0:
            out.append((p, market_p, actual))
    return out


def stake_probability(model_p: Any, market_p: Any = None) -> float:
    """Kelly uses the model probability; market values never stand in for it."""
    if model_p is None:
        return 0.0
    try:
        p = float(model_p)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(p):
        return 0.0
    return min(max(p, 1e-6), 1.0 - 1e-6)


def barnett_clarke_hold_rates(features: dict[str, Any]) -> tuple[float, float]:
    """Convert serve and return rates into per-server hold rates."""
    p1_serve = float(features.get("p1_srv_win", 0.62))
    p2_serve = float(features.get("p2_srv_win", 0.62))
    p1_return = float(features.get("p1_ret_win", 0.38))
    p2_return = float(features.get("p2_ret_win", 0.38))
    p1_hold = (p1_serve + (1.0 - p2_return)) / 2.0
    p2_hold = (p2_serve + (1.0 - p1_return)) / 2.0
    return (
        min(0.99, max(0.01, p1_hold)),
        min(0.99, max(0.01, p2_hold)),
    )


def walk_forward_windows(
    rows: Sequence[dict[str, Any]],
    window: int,
    embargo: timedelta,
    row_time: Callable[[dict[str, Any]], datetime],
    *,
    min_train_rows: int = 0,
) -> Iterator[tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    """Yield train/test splits whose train rows end before the embargo.

    Folds whose embargo-filtered training set has fewer than
    ``min_train_rows`` rows are skipped. A one-row training set measures the
    fitter, not the model, and drags out-of-fold metrics down.
    """
    if window < 1:
        return
    minimum = max(0, int(min_train_rows))
    ordered = list(rows)
    for i in range(1, len(ordered), window):
        test_rows = ordered[i : i + window]
        try:
            cutoff = row_time(test_rows[0]) - embargo
        except OverflowError:
            cutoff = row_time(test_rows[0])
        train_rows = [row for row in ordered[:i] if row_time(row) <= cutoff]
        if not train_rows or len(train_rows) < minimum:
            continue
        yield train_rows, test_rows
