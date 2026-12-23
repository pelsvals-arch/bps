"""Prequential Elo features; same-UTC-day outcomes update only after the batch."""
from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Iterable

from .types import FeatureRow, Match, validate


@dataclass
class Player:
    elo: float = 1500.0
    surface_elo: dict[str, float] = field(default_factory=dict)
    surface_n: dict[str, int] = field(default_factory=dict)
    total_n: int = 0
    history: deque[tuple[date, int, str]] = field(default_factory=deque)
    last_day: date | None = None

    def surface_rating(self, surface: str) -> float:
        return self.surface_elo.get(surface, self.elo)


class PrequentialElo:
    """Online ratings with batch-safe, pre-match feature generation."""

    def __init__(self, k: float = 24.0, surface_prior: float = 20.0) -> None:
        if not math.isfinite(k) or k <= 0:
            raise ValueError("k must be positive and finite")
        if not math.isfinite(surface_prior) or surface_prior <= 0:
            raise ValueError("surface_prior must be positive and finite")
        self.k = k
        self.surface_prior = surface_prior
        self.players: dict[str, Player] = defaultdict(Player)
        self._last_processed_day: date | None = None

    @staticmethod
    def probability(diff: float) -> float:
        z = max(-20.0, min(20.0, -diff / 400.0 * math.log(10.0)))
        return 1.0 / (1.0 + math.exp(z))

    def _features(self, match: Match) -> dict[str, float | str]:
        player_a = self.players[match.p1]
        player_b = self.players[match.p2]
        day = match.day
        cutoff = day - timedelta(days=365)

        for player in (player_a, player_b):
            while player.history and player.history[0][0] < cutoff:
                player.history.popleft()

        def summary(player: Player) -> tuple[int, int, int, int, int, int, int]:
            history = list(player.history)
            last_90 = [row for row in history if row[0] >= day - timedelta(days=90)]
            surface_rows = [row for row in history if row[2] == match.surface]
            last_30 = sum((day - row[0]).days <= 30 for row in history)
            return (
                len(history),
                sum(row[1] for row in history),
                len(last_90),
                sum(row[1] for row in last_90),
                last_30,
                len(surface_rows),
                sum(row[1] for row in surface_rows),
            )

        a_n, a_wins, a90_n, a90_wins, a30, a_surface_n, a_surface_wins = summary(
            player_a
        )
        b_n, b_wins, b90_n, b90_wins, b30, b_surface_n, b_surface_wins = summary(
            player_b
        )
        rest_a = (
            min(60, (day - player_a.last_day).days)
            if player_a.last_day and player_a.last_day < day
            else 60
        )
        rest_b = (
            min(60, (day - player_b.last_day).days)
            if player_b.last_day and player_b.last_day < day
            else 60
        )
        surface_a_n = player_a.surface_n.get(match.surface, 0)
        surface_b_n = player_b.surface_n.get(match.surface, 0)
        weight_a = surface_a_n / (surface_a_n + self.surface_prior)
        weight_b = surface_b_n / (surface_b_n + self.surface_prior)
        if match.surface == "unknown":
            weight_a = 0.0
            weight_b = 0.0
        rating_a = player_a.elo + weight_a * (
            player_a.surface_rating(match.surface) - player_a.elo
        )
        rating_b = player_b.elo + weight_b * (
            player_b.surface_rating(match.surface) - player_b.elo
        )
        return {
            "elo_diff": player_a.elo - player_b.elo,
            "surface_elo_diff": rating_a - rating_b,
            "matches_a_log": math.log1p(player_a.total_n),
            "matches_b_log": math.log1p(player_b.total_n),
            "form365_a": (a_wins + 5) / (a_n + 10),
            "form365_b": (b_wins + 5) / (b_n + 10),
            "form90_a": (a90_wins + 2) / (a90_n + 4),
            "form90_b": (b90_wins + 2) / (b90_n + 4),
            "surface_form365_a": (a_surface_wins + 2) / (a_surface_n + 4),
            "surface_form365_b": (b_surface_wins + 2) / (b_surface_n + 4),
            "matches30_diff": float(a30 - b30),
            "rest_days_diff": float(rest_a - rest_b),
            "surface_matches_a_log": math.log1p(surface_a_n),
            "surface_matches_b_log": math.log1p(surface_b_n),
            "tour": match.tour,
            "surface": match.surface,
            "best_of_5": float(match.best_of == 5),
        }

    def transform(self, matches: Iterable[Match]) -> list[FeatureRow]:
        ordered = validate(matches)
        if ordered and self._last_processed_day is not None:
            first_day = ordered[0].day
            if first_day <= self._last_processed_day:
                raise ValueError(
                    "transform calls must advance by UTC day; split same-day batches "
                    "would leak outcomes into later features"
                )
        output: list[FeatureRow] = []
        index = 0
        while index < len(ordered):
            day = ordered[index].day
            end = index
            while end < len(ordered) and ordered[end].day == day:
                end += 1
            batch = ordered[index:end]
            batch_features = [(match, self._features(match)) for match in batch]
            output.extend(
                FeatureRow(match, features) for match, features in batch_features
            )

            overall_deltas: dict[str, list[float]] = defaultdict(list)
            surface_deltas: dict[tuple[str, str], list[float]] = defaultdict(list)
            surface_base: dict[tuple[str, str], float] = {}
            for match, _ in batch_features:
                player_a = self.players[match.p1]
                player_b = self.players[match.p2]
                outcome = float(match.actual)
                delta = self.k * (
                    outcome - self.probability(player_a.elo - player_b.elo)
                )
                overall_deltas[match.p1].append(delta)
                overall_deltas[match.p2].append(-delta)
                if match.surface != "unknown":
                    key_a = (match.p1, match.surface)
                    key_b = (match.p2, match.surface)
                    rating_a = player_a.surface_rating(match.surface)
                    rating_b = player_b.surface_rating(match.surface)
                    surface_delta = self.k * (
                        outcome - self.probability(rating_a - rating_b)
                    )
                    surface_deltas[key_a].append(surface_delta)
                    surface_deltas[key_b].append(-surface_delta)
                    surface_base[key_a] = rating_a
                    surface_base[key_b] = rating_b

            for player_id, deltas in overall_deltas.items():
                self.players[player_id].elo += sum(deltas)
            for key, deltas in surface_deltas.items():
                player_id, surface = key
                player = self.players[player_id]
                player.surface_elo[surface] = surface_base[key] + sum(deltas)
                player.surface_n[surface] = player.surface_n.get(surface, 0) + len(deltas)

            for match, _ in batch_features:
                player_a = self.players[match.p1]
                player_b = self.players[match.p2]
                player_a.total_n += 1
                player_b.total_n += 1
                player_a.history.append((day, match.actual, match.surface))
                player_b.history.append((day, 1 - match.actual, match.surface))
                player_a.last_day = day
                player_b.last_day = day
            self._last_processed_day = day
            index = end
        return output


def build_features(matches: Iterable[Match]) -> list[FeatureRow]:
    return PrequentialElo().transform(matches)
