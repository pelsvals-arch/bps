"""Pure/helper functions extracted from dashboard for modularity."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from betdash.markets.consensus import consensus_prob
from betdash.tennis.markets import canonical_tennis_market, market_probabilities

SCORE_MARKET_MAX_AGE_HOURS = 6
ADAPTER_FRESHNESS_LIMIT_SEC = 900


def snapshot_state_badges(
    freshness_sec: float | None,
    version: str | None = None,
    correction_count: int = 0,
    model_version: str | None = None,
) -> list[str]:
    """Human-readable state markers for snapshot freshness and provenance."""
    if freshness_sec is None:
        badges = ["нет данных"]
    elif freshness_sec > ADAPTER_FRESHNESS_LIMIT_SEC:
        badges = ["устарело"]
    else:
        badges = ["актуально"]
    badges.append(f"версия {version}" if version else "версия неизвестна")
    if correction_count:
        badges.append(f"правок: {correction_count}")
    if model_version:
        badges.append(f"модель {model_version}")
    return badges


def _distribution_time_key(row: dict[str, Any]) -> tuple[int, Any]:
    value = row.get("observed_at")
    if isinstance(value, datetime):
        return (1, value.timestamp())
    return (0, str(value or ""))


def score_market_rows(
    distributions: list[dict[str, Any]],
    snapshots: list[Any],
    provider: str,
) -> list[dict[str, Any]]:
    """Aggregate score-derived probabilities into one row per match and market."""
    selected: dict[str, dict[str, Any]] = {}
    for row in distributions:
        if str(row.get("provider")) != provider:
            continue
        key = str(row.get("event_uid"))
        current = selected.get(key)
        if current is None or _distribution_time_key(row) >= _distribution_time_key(current):
            selected[key] = row
    by_event: dict[str, list[Any]] = {}
    usable = [
        snap
        for snap in snapshots
        if not bool(getattr(snap, "is_live", False))
        and isinstance(getattr(snap, "observed_at", None), datetime)
    ]
    for snap in usable:
        by_event.setdefault(str(getattr(snap, "event_uid", "")), []).append(snap)
    if not by_event:
        return []
    by_key: dict[tuple[str, str, float | None], list[Any]] = {}
    for event_snaps in by_event.values():
        reference = max(snap.observed_at for snap in event_snaps)
        for snap in event_snaps:
            if (
                abs((reference - snap.observed_at).total_seconds())
                > SCORE_MARKET_MAX_AGE_HOURS * 3600
            ):
                continue
            line = getattr(snap, "line", None)
            key = (str(getattr(snap, "event_uid", "")), str(getattr(snap, "market", "")), line)
            by_key.setdefault(key, []).append(snap)

    rows: list[dict[str, Any]] = []
    for (event_uid, market, line), market_snaps in by_key.items():
        dist_row = selected.get(event_uid)
        if dist_row is None or not dist_row.get("distribution"):
            continue
        try:
            probabilities = market_probabilities(dist_row["distribution"], market, line)
        except ValueError:
            continue
        best = max(market_snaps, key=lambda snap: float(getattr(snap, "odds_decimal", 0.0)))
        outcome = str(getattr(best, "outcome", ""))
        if outcome not in probabilities:
            continue
        odds = float(getattr(best, "odds_decimal", 0.0))
        model_prob = float(probabilities[outcome])
        market_prob, coverage = consensus_prob(market_snaps, outcome)
        valid = coverage >= 2 and 0.0 < market_prob < 1.0 and odds > 1.0
        rows.append(
            {
                "event_uid": event_uid,
                "market": market,
                "market_canonical": canonical_tennis_market(market),
                "line": line,
                "provider": provider,
                "outcome": outcome,
                "best_odds": odds,
                "bookmaker": getattr(best, "bookmaker", None),
                "model_prob": model_prob,
                "market_prob": market_prob if valid else None,
                "value_ev": (odds * model_prob - 1.0) if valid else None,
            }
        )
    return rows


def tennis_only(rows: Any) -> list[Any]:
    """Keep only rows/events belonging to the single supported sport."""

    def _sport(row: Any) -> Any:
        if isinstance(row, dict):
            return row.get("sport")
        return getattr(row, "sport", None)

    if rows is None:
        return []
    return [row for row in rows if str(_sport(row) or "").strip().lower() == "tennis"]
