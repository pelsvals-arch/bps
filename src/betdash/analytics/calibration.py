"""Small, dependency-free calibration and market-parity helpers.

All functions accept already out-of-sample (probability, outcome) pairs.
The caller is responsible for avoiding training leakage before calling them.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

Pair = tuple[float, int]

# Markets sharing one calibration curve. Unknown markets stay uncalibrated.
MARKET_CALIBRATION_GROUPS: tuple[str, ...] = (
    "match_winner",
    "total_games",
    "game_handicap",
    "total_points",
    "set_handicap",
)
_MARKET_GROUP_ALIASES: dict[str, str] = {
    "match_winner": "match_winner",
    "total_games": "total_games",
    "game_handicap": "game_handicap",
    "spread": "game_handicap",
    "total_points": "total_points",
    "set_handicap": "set_handicap",
    "set_game_handicap": "set_handicap",
}


def market_group(market: str | None) -> str:
    """Return the calibration group for a canonical market ('' when unknown)."""
    return _MARKET_GROUP_ALIASES.get(str(market or ""), "")


def _clean_pairs(pairs: Iterable[Pair]) -> list[Pair]:
    out: list[Pair] = []
    for p, a in pairs:
        try:
            prob = float(p)
            actual = int(a)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(prob) or actual not in (0, 1):
            continue
        out.append((min(max(prob, 1e-6), 1.0 - 1e-6), actual))
    return out


def fit_isotonic(pairs: Iterable[Pair]) -> list[tuple[float, float, float]]:
    """Pool-adjacent-violators isotonic fit; returns (x_lo, x_hi, value) blocks."""
    data = sorted(_clean_pairs(pairs), key=lambda row: row[0])
    if not data:
        return []
    blocks: list[list[float]] = []
    for x, y in data:
        blocks.append([x, x, float(y), 1.0])
        while len(blocks) > 1:
            left, right = blocks[-2], blocks[-1]
            if left[2] / left[3] <= right[2] / right[3]:
                break
            merged = [
                left[0],
                right[1],
                left[2] + right[2],
                left[3] + right[3],
            ]
            blocks[-2:] = [merged]
    return [(b[0], b[1], b[2] / b[3]) for b in blocks]


def predict_isotonic(
    breakpoints: Sequence[tuple[float, float, float]], probs: Iterable[float]
) -> list[float]:
    if not breakpoints:
        return [float(p) for p in probs]
    out: list[float] = []
    for raw in probs:
        try:
            p = float(raw)
        except (TypeError, ValueError):
            p = 0.5
        chosen = breakpoints[0][2]
        for lo, hi, value in breakpoints:
            if p <= hi:
                chosen = value
                break
        else:
            chosen = breakpoints[-1][2]
        out.append(chosen)
    return out


def _logit(prob: float) -> float:
    p = min(max(float(prob), 1e-6), 1.0 - 1e-6)
    return math.log(p / (1.0 - p))


def _sigmoid(value: float) -> float:
    if value >= 0:
        return 1.0 / (1.0 + math.exp(-value))
    z = math.exp(value)
    return z / (1.0 + z)


def fit_platt(pairs: Iterable[Pair]) -> dict[str, float] | None:
    """Fit Platt scaling ``sigmoid(a * logit(p) + b)`` by Newton-Raphson.

    Returns None when there is nothing to learn (fewer than two rows or a
    single observed class).
    """
    data = _clean_pairs(pairs)
    if len(data) < 2 or len({actual for _, actual in data}) < 2:
        return None
    a, b = 1.0, 0.0
    for _ in range(50):
        grad_a = grad_b = 0.0
        hess_aa = hess_ab = hess_bb = 0.0
        for prob, actual in data:
            x = _logit(prob)
            pred = _sigmoid(a * x + b)
            weight = max(pred * (1.0 - pred), 1e-9)
            residual = pred - actual
            grad_a += residual * x
            grad_b += residual
            hess_aa += weight * x * x
            hess_ab += weight * x
            hess_bb += weight
        # A light ridge keeps the 2x2 system invertible on tiny samples.
        hess_aa += 1e-6
        hess_bb += 1e-6
        det = hess_aa * hess_bb - hess_ab * hess_ab
        step_a = (hess_bb * grad_a - hess_ab * grad_b) / det
        step_b = (hess_aa * grad_b - hess_ab * grad_a) / det
        a -= step_a
        b -= step_b
        if abs(step_a) + abs(step_b) < 1e-9:
            break
    return {"a": a, "b": b, "n": float(len(data))}


def predict_platt(model: Mapping[str, Any], probs: Iterable[float]) -> list[float]:
    """Apply a fitted Platt model; returns probabilities clipped to (0, 1)."""
    a = float(model.get("a", 1.0))
    b = float(model.get("b", 0.0))
    out: list[float] = []
    for raw in probs:
        try:
            p = float(raw)
        except (TypeError, ValueError):
            p = 0.5
        out.append(min(max(_sigmoid(a * _logit(p) + b), 1e-6), 1.0 - 1e-6))
    return out


def _clean_breakpoints(value: Any) -> list[tuple[float, float, float]]:
    if not isinstance(value, (list, tuple)):
        return []
    blocks: list[tuple[float, float, float]] = []
    for item in value:
        try:
            lo, hi, prob = (float(part) for part in item)
        except (TypeError, ValueError):
            continue
        if not all(math.isfinite(part) for part in (lo, hi, prob)):
            continue
        blocks.append((min(lo, hi), max(lo, hi), min(max(prob, 0.0), 1.0)))
    return sorted(blocks)


def migrate_calibration_checkpoint(raw: Any) -> dict[str, dict[str, Any]]:
    """Normalize old and new checkpoint calibration formats.

    The legacy format is a single isotonic breakpoint list shared by every
    market; it migrates to the match_winner group. Entries are
    ``{"breakpoints": [...], "n": samples | None}``; ``n`` is None for
    migrated legacy curves because the old format stored no sample count.
    """
    if isinstance(raw, (list, tuple)):
        breakpoints = _clean_breakpoints(raw)
        if not breakpoints:
            return {}
        return {"match_winner": {"breakpoints": breakpoints, "n": None}}
    if not isinstance(raw, Mapping):
        return {}
    migrated: dict[str, dict[str, Any]] = {}
    for key, entry in raw.items():
        group = market_group(str(key))
        if not group:
            continue
        if isinstance(entry, Mapping):
            breakpoints = _clean_breakpoints(entry.get("breakpoints"))
            samples = entry.get("n")
            platt = entry.get("platt")
            shrink = entry.get("shrink")
            method = entry.get("method")
        else:
            breakpoints = _clean_breakpoints(entry)
            samples = None
            platt = shrink = method = None
        try:
            n = int(samples) if samples is not None else None
        except (TypeError, ValueError):
            n = None
        normalized: dict[str, Any] = {"breakpoints": breakpoints, "n": n}
        if isinstance(platt, Mapping):
            try:
                normalized["platt"] = {"a": float(platt["a"]), "b": float(platt["b"])}
            except (KeyError, TypeError, ValueError):
                pass
        if shrink is not None:
            try:
                normalized["shrink"] = min(max(float(shrink), 0.0), 1.0)
            except (TypeError, ValueError):
                pass
        if isinstance(method, str) and method:
            normalized["method"] = method
        migrated[group] = normalized
    return migrated


def fit_market_calibration(
    pairs_by_group: Mapping[str, Iterable[Pair]],
    min_samples: int = 100,
    *,
    method: str = "isotonic",
    shrink: float = 0.5,
    method_by_group: Mapping[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Fit one curve per market group, identity below ``min_samples``.

    ``method`` is ``isotonic`` (default), ``platt``, ``isotonic_shrunk``
    (isotonic mixed with the raw probability by ``shrink``), or one of the
    ``isotonic_shrunk_<fraction>`` variants. ``method_by_group`` overrides the
    method for individual market groups (for example a group whose OOF
    comparison clearly prefers Platt).
    """
    minimum = max(0, int(min_samples))
    calibration: dict[str, dict[str, Any]] = {}
    for group in MARKET_CALIBRATION_GROUPS:
        pairs = _clean_pairs(pairs_by_group.get(group, []))
        if not pairs:
            continue
        if len(pairs) < minimum:
            calibration[group] = {"breakpoints": [], "n": len(pairs)}
            continue
        group_method = (method_by_group or {}).get(group, method)
        if group_method == "isotonic_shrunk":
            fraction = min(max(float(shrink), 0.0), 1.0)
            group_method = f"isotonic_shrunk_{fraction}"
        entry = _spec_for_method(group_method, pairs, minimum)
        entry["n"] = len(pairs)
        calibration[group] = entry
    return calibration


def _calibration_method(entry: Mapping[str, Any]) -> str:
    method = entry.get("method")
    if isinstance(method, str) and method:
        return method
    if isinstance(entry.get("platt"), Mapping):
        return "platt"
    try:
        shrink = float(entry.get("shrink") or 0.0)
    except (TypeError, ValueError):
        shrink = 0.0
    if shrink > 0.0:
        return "isotonic_shrunk"
    return "isotonic" if entry.get("breakpoints") else "identity"


def _apply_spec(entry: Mapping[str, Any], prob: float) -> float:
    raw = min(max(float(prob), 1e-6), 1.0 - 1e-6)
    method = _calibration_method(entry)
    if method == "platt":
        platt = entry.get("platt")
        if isinstance(platt, Mapping):
            return float(predict_platt(platt, [raw])[0])
        return raw
    breakpoints = _clean_breakpoints(entry.get("breakpoints"))
    if not breakpoints:
        return raw
    value = float(predict_isotonic(breakpoints, [raw])[0])
    if method == "isotonic_shrunk":
        try:
            shrink = min(max(float(entry.get("shrink") or 0.0), 0.0), 1.0)
        except (TypeError, ValueError):
            shrink = 0.0
        value = (1.0 - shrink) * value + shrink * raw
    return min(max(value, 1e-6), 1.0 - 1e-6)


def apply_market_calibration(
    calibration: Mapping[str, Any] | None,
    market: str | None,
    prob: float,
    min_samples: int = 0,
) -> tuple[float, str, int]:
    """Calibrate one probability for its market group.

    Returns ``(probability, group, samples)``; the probability is unchanged
    when the group has no curve or fewer than ``min_samples`` samples.
    """
    try:
        raw = float(prob)
    except (TypeError, ValueError):
        raw = 0.5
    if not math.isfinite(raw):
        raw = 0.5
    raw = min(max(raw, 1e-6), 1.0 - 1e-6)
    group = market_group(market)
    entry = calibration.get(group) if isinstance(calibration, Mapping) and group else None
    if not isinstance(entry, Mapping):
        return raw, group, 0
    try:
        samples = int(entry.get("n") or 0)
    except (TypeError, ValueError):
        samples = 0
    if samples < max(0, int(min_samples)):
        return raw, group, samples
    return _apply_spec(entry, raw), group, samples


def calibration_group_counts(calibration: Mapping[str, Any] | None) -> dict[str, int]:
    """Per-group fitted sample counts for metrics."""
    if not isinstance(calibration, Mapping):
        return {}
    counts: dict[str, int] = {}
    for group, entry in calibration.items():
        if not isinstance(entry, Mapping):
            continue
        try:
            counts[str(group)] = int(entry.get("n") or 0)
        except (TypeError, ValueError):
            counts[str(group)] = 0
    return counts


CALIBRATION_METHODS: tuple[str, ...] = (
    "identity",
    "isotonic",
    "platt",
    "isotonic_shrunk_0.25",
    "isotonic_shrunk_0.5",
    "isotonic_shrunk_0.75",
)


def _spec_for_method(method: str, pairs: Sequence[Pair], min_samples: int) -> dict[str, Any]:
    if method == "identity":
        return {"breakpoints": []}
    if len(pairs) < max(0, int(min_samples)):
        return {"breakpoints": []}
    if method == "platt":
        platt = fit_platt(pairs)
        return {"breakpoints": [], "platt": platt} if platt is not None else {"breakpoints": []}
    entry: dict[str, Any] = {"breakpoints": fit_isotonic(pairs)}
    if method.startswith("isotonic_shrunk_"):
        try:
            entry["shrink"] = float(method.rsplit("_", 1)[-1])
        except ValueError:
            entry["shrink"] = 0.0
    return entry


def compare_calibration_methods(
    pairs: Iterable[Pair],
    min_samples: int = 100,
    validation_size: int = 10,
) -> dict[str, Any]:
    """Compare calibration methods on expanding time folds.

    Only pre-holdout OOF pairs may be passed. Each fold fits on the past and
    validates on the next block, so a validation row is never part of its own
    fit. This is evidence for choosing a method, never a holdout score.
    """
    data = _clean_pairs(pairs)
    block = max(1, int(validation_size))
    start = max(int(min_samples), 2)
    folds: list[dict[str, Any]] = []
    predictions: dict[str, list[Pair]] = {method: [] for method in CALIBRATION_METHODS}
    fold_wins: dict[str, int] = {method: 0 for method in CALIBRATION_METHODS}
    while start + 1 <= len(data):
        end = min(start + block, len(data))
        fit_pairs = data[:start]
        validation = data[start:end]
        fold_methods: dict[str, Any] = {}
        for method in CALIBRATION_METHODS:
            spec = _spec_for_method(method, fit_pairs, min_samples)
            probs = [_apply_spec(spec, p) for p, _ in validation]
            scored = list(zip(probs, [a for _, a in validation]))
            predictions[method].extend(scored)
            report = calibration_report(scored)
            fold_methods[method] = {
                "n": report["n"],
                "log_loss": report["log_loss"],
                "brier": report["brier"],
                "ece": report["ece"],
            }
        fold_winner = min(fold_methods, key=lambda name: float(fold_methods[name]["log_loss"]))
        fold_wins[fold_winner] += 1
        folds.append(
            {
                "train": len(fit_pairs),
                "validation": len(validation),
                "winner": fold_winner,
                "methods": fold_methods,
            }
        )
        start = end

    methods: dict[str, Any] = {}
    for method in CALIBRATION_METHODS:
        if not predictions[method]:
            continue
        report = calibration_report(predictions[method])
        methods[method] = {
            "n": report["n"],
            "log_loss": report["log_loss"],
            "brier": report["brier"],
            "ece": report["ece"],
        }
    best: str | None = None
    if methods:
        best = min(methods, key=lambda name: float(methods[name]["log_loss"]))
    clear = False
    if len(folds) >= 2 and best is not None and best not in {"identity", "isotonic"}:
        best_ll = float(methods[best]["log_loss"])
        isotonic_ll = float(methods.get("isotonic", {}).get("log_loss") or math.inf)
        identity_ll = float(methods.get("identity", {}).get("log_loss") or math.inf)
        consistent = fold_wins.get(best, 0) * 2 >= len(folds)
        clear = consistent and best_ll + 0.01 < isotonic_ll and best_ll + 0.01 < identity_ll
    return {
        "n": len(data),
        "min_samples": int(min_samples),
        "validation_size": block,
        "folds": folds,
        "fold_wins": fold_wins,
        "methods": methods,
        "best": best,
        "clear": clear,
        "reason": (
            "insufficient pre-holdout samples"
            if not folds
            else "clear winner"
            if clear
            else "inconclusive; keep isotonic"
        ),
    }


def _scores(pairs: Sequence[Pair]) -> dict[str, float | None]:
    if not pairs:
        return {"brier": None, "log_loss": None}
    brier = sum((p - a) ** 2 for p, a in pairs) / len(pairs)
    log_loss = -sum(a * math.log(p) + (1 - a) * math.log(1 - p) for p, a in pairs) / len(pairs)
    return {"brier": brier, "log_loss": log_loss}


def calibration_report(pairs: Iterable[Pair], bins: int = 10) -> dict[str, Any]:
    data = _clean_pairs(pairs)
    scores = _scores(data)
    buckets: list[dict[str, Any]] = []
    bin_count = max(1, int(bins))
    for i in range(bin_count):
        lo, hi = i / bin_count, (i + 1) / bin_count
        last = i == bin_count - 1
        # Only the final bin may include its upper edge; the previous
        # `p <= hi` fallback also matched every earlier probability and
        # double-counted the whole sample in the last bin.
        bucket = [(p, a) for p, a in data if (lo <= p < hi) or (last and p == hi)]
        if not bucket:
            continue
        avg_pred = sum(p for p, _ in bucket) / len(bucket)
        avg_actual = sum(a for _, a in bucket) / len(bucket)
        gap = avg_pred - avg_actual
        buckets.append(
            {
                "bin_lo": lo,
                "bin_hi": hi,
                "count": float(len(bucket)),
                "avg_pred": avg_pred,
                "avg_actual": avg_actual,
                "gap": gap,
                "direction": "over" if gap > 0 else "under" if gap < 0 else "none",
            }
        )
    ece = (
        sum(float(b["count"]) * abs(float(b["gap"])) for b in buckets) / len(data)
        if data and buckets
        else None
    )
    return {
        "n": len(data),
        "brier": scores["brier"],
        "log_loss": scores["log_loss"],
        "ece": ece,
        "bins": buckets,
    }


def apply_blend(p_model: float, p_market: float, alpha: float) -> float:
    """Blend a model probability with a de-vigged market probability."""
    a = min(max(float(alpha), 0.0), 1.0)
    blended = (1.0 - a) * float(p_model) + a * float(p_market)
    return min(max(blended, 1e-6), 1.0 - 1e-6)


def fit_blend_alpha(pairs: Iterable[tuple[float, float, int]]) -> float:
    """Pick the market weight with the lowest Brier score on OOF pairs."""
    rows = list(pairs)
    if not rows:
        return 0.0
    best_alpha, best_score = 0.0, float("inf")
    for step in range(0, 11):
        alpha = step / 10.0
        score = sum(
            (apply_blend(mp, kp, alpha) - int(actual)) ** 2 for mp, kp, actual in rows
        ) / len(rows)
        if score < best_score:
            best_alpha, best_score = alpha, score
    return best_alpha


def kelly_fraction(
    p: float, decimal_odds: float, fraction: float = 0.5, cap: float = 0.08
) -> float:
    """Fractional Kelly stake for decimal odds, floors at zero and caps risk."""
    b = float(decimal_odds) - 1.0
    prob = min(max(float(p), 0.0), 1.0)
    if b <= 0.0:
        return 0.0
    full = (b * prob - (1.0 - prob)) / b
    safe_fraction = max(0.0, float(fraction))
    stake = max(0.0, full * safe_fraction)
    return max(0.0, min(stake, max(0.0, float(cap))))


def market_comparison(rows: Iterable[tuple[float, float, int]]) -> dict[str, float | None]:
    """Compare model probabilities with devigged market probabilities."""
    model: list[Pair] = []
    market: list[Pair] = []
    for model_p, market_p, actual in rows:
        cleaned = _clean_pairs([(model_p, actual), (market_p, actual)])
        model.append(cleaned[0])
        market.append(cleaned[1])
    ms, ks = _scores(model), _scores(market)
    delta = (
        None
        if ms["log_loss"] is None or ks["log_loss"] is None
        else float(ks["log_loss"]) - float(ms["log_loss"])
    )
    return {
        "n": len(model),
        "log_loss_model": ms["log_loss"],
        "log_loss_market": ks["log_loss"],
        "brier_model": ms["brier"],
        "brier_market": ks["brier"],
        "delta_log_loss": delta,
    }
