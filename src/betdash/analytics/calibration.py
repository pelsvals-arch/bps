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
        else:
            breakpoints = _clean_breakpoints(entry)
            samples = None
        try:
            n = int(samples) if samples is not None else None
        except (TypeError, ValueError):
            n = None
        migrated[group] = {"breakpoints": breakpoints, "n": n}
    return migrated


def fit_market_calibration(
    pairs_by_group: Mapping[str, Iterable[Pair]],
    min_samples: int = 100,
) -> dict[str, dict[str, Any]]:
    """Fit one isotonic curve per market group, identity below ``min_samples``."""
    minimum = max(0, int(min_samples))
    calibration: dict[str, dict[str, Any]] = {}
    for group in MARKET_CALIBRATION_GROUPS:
        pairs = _clean_pairs(pairs_by_group.get(group, []))
        if not pairs:
            continue
        calibration[group] = {
            "breakpoints": fit_isotonic(pairs) if len(pairs) >= minimum else [],
            "n": len(pairs),
        }
    return calibration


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
    breakpoints = _clean_breakpoints(entry.get("breakpoints"))
    if not breakpoints or samples < max(0, int(min_samples)):
        return raw, group, samples
    value = float(predict_isotonic(breakpoints, [raw])[0])
    return min(max(value, 1e-6), 1.0 - 1e-6), group, samples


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


def _scores(pairs: Sequence[Pair]) -> dict[str, float | None]:
    if not pairs:
        return {"brier": None, "log_loss": None}
    brier = sum((p - a) ** 2 for p, a in pairs) / len(pairs)
    log_loss = -sum(a * math.log(p) + (1 - a) * math.log(1 - p) for p, a in pairs) / len(pairs)
    return {"brier": brier, "log_loss": log_loss}


def calibration_report(pairs: Iterable[Pair], bins: int = 10) -> dict[str, Any]:
    data = _clean_pairs(pairs)
    scores = _scores(data)
    buckets: list[dict[str, float]] = []
    bin_count = max(1, int(bins))
    for i in range(bin_count):
        lo, hi = i / bin_count, (i + 1) / bin_count
        bucket = [(p, a) for p, a in data if (lo <= p < hi) or (i == bin_count - 1 and p <= hi)]
        if not bucket:
            continue
        avg_pred = sum(p for p, _ in bucket) / len(bucket)
        avg_actual = sum(a for _, a in bucket) / len(bucket)
        buckets.append(
            {
                "bin_lo": lo,
                "bin_hi": hi,
                "count": float(len(bucket)),
                "avg_pred": avg_pred,
                "avg_actual": avg_actual,
                "gap": avg_pred - avg_actual,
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
