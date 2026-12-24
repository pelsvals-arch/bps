"""Tune Elo parameters on historical match rows.

The Sackmann feature builder keeps an online Elo rating for every player and a
second rating per surface. Both use the same K factor and the pre-event blend
``surface_weight * surface_elo + (1 - surface_weight) * overall_elo``. Those
constants were previously hard-coded, so this module replays match history for
candidate parameter combinations and keeps the one with the lowest Brier score
on the validation window.

Match rows are plain mappings with ``tourney_date`` (``YYYYMMDD``), ``surface``,
``winner_name`` and ``loser_name`` keys, matching the ``sackmann_matches``
table. Grading starts at ``validation_start`` so earlier matches only warm up
the ratings.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_K = 32.0
DEFAULT_SURFACE_WEIGHT = 0.6
DEFAULT_K_GRID = (16.0, 24.0, 32.0, 40.0, 48.0, 64.0, 80.0)
DEFAULT_SURFACE_WEIGHTS = (0.0, 0.4, 0.5, 0.6, 0.8, 1.0)
DEFAULT_ELO = 1500.0
ELO_SCALE = 400.0
DEFAULT_CONFIG_PATH = Path(os.environ.get("BETDASH_ELO_CONFIG", "data/elo_tuning.json"))

Match = tuple[str, str, str, str]


@dataclass(frozen=True)
class EloConfig:
    """K factor and surface blend weight used by the Sackmann Elo model."""

    k: float = DEFAULT_K
    surface_weight: float = DEFAULT_SURFACE_WEIGHT

    def __post_init__(self) -> None:
        if not math.isfinite(self.k) or self.k <= 0.0:
            raise ValueError(f"Elo K must be a positive finite number, got {self.k!r}")
        if not 0.0 <= self.surface_weight <= 1.0:
            raise ValueError(f"surface_weight must be between 0 and 1, got {self.surface_weight!r}")


def elo_probability(rating_a: float, rating_b: float) -> float:
    """Win probability of ``rating_a`` against ``rating_b``."""
    return 1.0 / (1.0 + 10.0 ** ((rating_b - rating_a) / ELO_SCALE))


def _match_rows(rows: Iterable[Mapping[str, Any]]) -> list[Match]:
    matches: list[Match] = []
    for row in rows:
        played = str(row.get("tourney_date") or "").strip()
        winner = str(row.get("winner_name") or "").strip().lower()
        loser = str(row.get("loser_name") or "").strip().lower()
        if not played or not winner or not loser:
            continue
        surface = str(row.get("surface") or "").strip().lower()
        matches.append((played, surface, winner, loser))
    matches.sort(key=lambda match: match[0])
    return matches


def evaluate_elo_config(
    rows: Iterable[Mapping[str, Any]],
    config: EloConfig,
    validation_start: str,
) -> dict[str, Any]:
    """Replay ``rows`` with ``config`` and score the validation window."""
    overall: dict[str, float] = {}
    per_surface: dict[str, dict[str, float]] = {}
    squared_errors = 0.0
    scored = 0

    for played, surface, winner, loser in _match_rows(rows):
        rating_w = overall.get(winner, DEFAULT_ELO)
        rating_l = overall.get(loser, DEFAULT_ELO)
        p_overall = elo_probability(rating_w, rating_l)

        if surface:
            surface_ratings = per_surface.setdefault(surface, {})
            surface_w = surface_ratings.get(winner, DEFAULT_ELO)
            surface_l = surface_ratings.get(loser, DEFAULT_ELO)
            p_surface = elo_probability(surface_w, surface_l)
            weight = config.surface_weight
        else:
            surface_ratings = {}
            surface_w = surface_l = DEFAULT_ELO
            p_surface = 0.5
            weight = 0.0

        p_win = weight * p_surface + (1.0 - weight) * p_overall
        if played >= validation_start:
            # Two ordered outcomes per match: winner (p) and loser (1 - p).
            squared_errors += (p_win - 1.0) ** 2 + (1.0 - p_win) ** 2
            scored += 1

        overall[winner] = rating_w + config.k * (1.0 - p_overall)
        overall[loser] = rating_l + config.k * (0.0 - p_overall)
        if surface:
            surface_ratings[winner] = surface_w + config.k * (1.0 - p_surface)
            surface_ratings[loser] = surface_l + config.k * (0.0 - p_surface)

    brier = squared_errors / (2.0 * scored) if scored else float("nan")
    return {"config": config, "brier": brier, "matches": scored}


def tune_elo(
    rows: Iterable[Mapping[str, Any]],
    *,
    k_values: Sequence[float],
    surface_weights: Sequence[float],
    validation_start: str,
) -> dict[str, Any]:
    """Grid-search Elo parameters and return the best Brier configuration."""
    materialized = list(rows)
    results = [
        evaluate_elo_config(
            materialized,
            EloConfig(k=float(k), surface_weight=float(weight)),
            validation_start=validation_start,
        )
        for k in k_values
        for weight in surface_weights
    ]
    viable = [result for result in results if result["matches"] > 0]
    if not viable:
        raise ValueError("no matches in the validation window")
    viable.sort(key=lambda result: result["brier"])
    return {
        "validation_start": validation_start,
        "best": dict(viable[0]),
        "results": viable,
    }


def default_validation_start(rows: Iterable[Mapping[str, Any]]) -> str:
    """Use the date of the last fifth of the history as the tuning split."""
    matches = _match_rows(rows)
    if not matches:
        raise ValueError("no matches to tune on")
    index = min(int(len(matches) * 0.8), len(matches) - 1)
    return matches[index][0]


def save_elo_config(path: str | Path, config: EloConfig) -> None:
    """Write the tuned configuration as JSON."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"k": config.k, "surface_weight": config.surface_weight}
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def load_elo_config(path: str | Path) -> EloConfig:
    """Read a tuned configuration, falling back to defaults when unusable."""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return EloConfig()
    if not isinstance(payload, dict):
        return EloConfig()
    try:
        k = float(payload.get("k", DEFAULT_K))
        weight = float(payload.get("surface_weight", DEFAULT_SURFACE_WEIGHT))
    except (TypeError, ValueError):
        return EloConfig()
    if not math.isfinite(k) or k <= 0.0 or not 0.0 <= weight <= 1.0:
        return EloConfig()
    return EloConfig(k=k, surface_weight=weight)


_CACHED_CONFIG: tuple[tuple[str, int, int], EloConfig] | None = None


def current_elo_config(path: str | Path | None = None) -> EloConfig:
    """Load the tuned configuration, cached until the file changes."""
    global _CACHED_CONFIG
    resolved = Path(path or DEFAULT_CONFIG_PATH)
    try:
        stat = resolved.stat()
    except OSError:
        return EloConfig()
    key = (str(resolved), stat.st_mtime_ns, stat.st_size)
    if _CACHED_CONFIG is not None and _CACHED_CONFIG[0] == key:
        return _CACHED_CONFIG[1]
    config = load_elo_config(resolved)
    _CACHED_CONFIG = (key, config)
    return config
