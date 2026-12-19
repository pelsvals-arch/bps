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
    history: deque[tuple[date, int, str]] = field(default_factory=lambda: deque())
    last_day: date | None = None

    def surface_rating(self, surface: str) -> float:
        return self.surface_elo.get(surface, self.elo)


class PrequentialElo:
    def __init__(self, k: float = 24.0, surface_prior: float = 20.0) -> None:
        if not math.isfinite(k) or k <= 0 or not math.isfinite(surface_prior) or surface_prior <= 0:
            raise ValueError("k and surface_prior must be positive finite values")
        self.k = k
        self.surface_prior = surface_prior
        self.players: dict[str, Player] = defaultdict(Player)

    @staticmethod
    def probability(diff: float) -> float:
        z = max(-20.0, min(20.0, -diff / 400.0 * math.log(10.0)))
        return 1.0 / (1.0 + math.exp(z))

    def _features(self, match: Match) -> dict[str, float | str]:
        a, b = self.players[match.p1], self.players[match.p2]
        day = match.day
        cutoff = day - timedelta(days=365)
        while a.history and a.history[0][0] < cutoff:
            a.history.popleft()
        while b.history and b.history[0][0] < cutoff:
            b.history.popleft()
        def summary(p: Player) -> tuple[int, int, int]:
            n = len(p.history)
            wins = sum(item[1] for item in p.history)
            last_30 = sum((day - item[0]).days <= 30 for item in p.history)
            return n, wins, last_30
        an, aw, a30 = summary(a)
        bn, bw, b30 = summary(b)
        rest_a = min(60, (day - a.last_day).days) if a.last_day else 60
        rest_b = min(60, (day - b.last_day).days) if b.last_day else 60
        sa = a.surface_n.get(match.surface, 0)
        sb = b.surface_n.get(match.surface, 0)
        wa = sa / (sa + self.surface_prior)
        wb = sb / (sb + self.surface_prior)
        ra = a.elo + wa * (a.surface_rating(match.surface) - a.elo)
        rb = b.elo + wb * (b.surface_rating(match.surface) - b.elo)
        return {
            "elo_diff": a.elo - b.elo,
            "surface_elo_diff": ra - rb,
            "matches_a_log": math.log1p(a.total_n),
            "matches_b_log": math.log1p(b.total_n),
            "form365_a": (aw + 5) / (an + 10),
            "form365_b": (bw + 5) / (bn + 10),
            "matches30_diff": float(a30 - b30),
            "rest_days_diff": float(rest_a - rest_b),
            "surface_matches_a_log": math.log1p(sa),
            "surface_matches_b_log": math.log1p(sb),
            "tour": match.tour,
            "surface": match.surface,
            "best_of_5": float(match.best_of == 5),
        }

    def transform(self, matches: Iterable[Match]) -> list[FeatureRow]:
        ordered = validate(matches)
        output: list[FeatureRow] = []
        i = 0
        while i < len(ordered):
            day = ordered[i].day
            j = i
            while j < len(ordered) and ordered[j].day == day:
                j += 1
            batch = ordered[i:j]
            batch_features = [(m, self._features(m)) for m in batch]
            output.extend(FeatureRow(m, x) for m, x in batch_features)

            overall_delta: dict[str, list[float]] = defaultdict(list)
            surface_delta: dict[tuple[str, str], list[float]] = defaultdict(list)
            surface_base: dict[tuple[str, str], float] = {}
            for match, _ in batch_features:
                p1, p2 = self.players[match.p1], self.players[match.p2]
                outcome = float(match.actual)
                p = self.probability(p1.elo - p2.elo)
                d = self.k * (outcome - p)
                overall_delta[match.p1].append(d)
                overall_delta[match.p2].append(-d)
                r1, r2 = p1.surface_rating(match.surface), p2.surface_rating(match.surface)
                ds = self.k * (outcome - self.probability(r1 - r2))
                surface_delta[(match.p1, match.surface)].append(ds)
                surface_delta[(match.p2, match.surface)].append(-ds)
                surface_base[(match.p1, match.surface)] = r1
                surface_base[(match.p2, match.surface)] = r2

            for player_id, deltas in overall_delta.items():
                self.players[player_id].elo += sum(deltas) / len(deltas)
            for key, deltas in surface_delta.items():
                pid, surface = key
                count = self.players[pid].surface_n.get(surface, 0)
                # Surface track starts from pre-day overall rating; today's results are applied once.
                base = surface_base[key]
                self.players[pid].surface_elo[surface] = base + sum(deltas) / len(deltas)
                self.players[pid].surface_n[surface] = count + len(deltas)

            for match, _ in batch_features:
                a, b = self.players[match.p1], self.players[match.p2]
                a.total_n += 1
                b.total_n += 1
                a.history.append((day, match.actual, match.surface))
                b.history.append((day, 1 - match.actual, match.surface))
                a.last_day = day
                b.last_day = day
            i = j
        return output


def build_features(matches: Iterable[Match]) -> list[FeatureRow]:
    return PrequentialElo().transform(matches)
