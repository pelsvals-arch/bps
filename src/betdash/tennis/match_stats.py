"""Match statistics summaries from Flashscore sidecar payloads."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _value(entry: Mapping[str, Any], side: str) -> Any:
    numeric = entry.get(f"{side}_value")
    return numeric if numeric is not None else entry.get(side)


def statistics_summary(
    payload: Mapping[str, Any],
) -> dict[str, dict[str, dict[str, Any]]]:
    """Normalize a statistics payload to ``period -> group -> statistic``.

    Each statistic keeps the display value and the numeric value for both
    sides. Missing or malformed sections are skipped instead of failing the
    caller, because the sidecar schema changes over time.
    """
    periods: dict[str, dict[str, dict[str, Any]]] = {}
    for period in payload.get("periods") or []:
        if not isinstance(period, Mapping):
            continue
        period_name = str(period.get("period") or "?")
        groups: dict[str, dict[str, Any]] = {}
        for group in period.get("groups") or []:
            if not isinstance(group, Mapping):
                continue
            group_name = str(group.get("category") or "?")
            stats: dict[str, Any] = {}
            for entry in group.get("statistics") or []:
                if not isinstance(entry, Mapping):
                    continue
                stats[str(entry.get("name") or "?")] = {
                    "home": _value(entry, "home"),
                    "away": _value(entry, "away"),
                }
            groups[group_name] = stats
        periods[period_name] = groups
    return periods


def serve_coverage(
    observations: Mapping[int, tuple[int, int]], prior_points: float = 20.0
) -> dict[str, dict[str, float | int]]:
    """How much of each serve estimate comes from observed points.

    ``coverage`` is the Beta-binomial weight ``n / (n + prior_points)``:
    0 means the estimate is pure prior, 1 means the prior is negligible.
    """
    out: dict[str, dict[str, float | int]] = {}
    for side in (1, 2):
        won, played = observations.get(side, (0, 0))
        played = max(0, int(played))
        won = min(max(0, int(won)), played)
        out[f"p{side}"] = {
            "points_won": won,
            "points_played": played,
            "coverage": played / (played + prior_points) if prior_points > 0 else 1.0,
        }
    return out
