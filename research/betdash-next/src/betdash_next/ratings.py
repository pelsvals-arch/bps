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
        if not math.isfinite(k) or k <= 0 or not math.isfinite(surface_prior) or surface_prior <= 0:
            raise ValueError("k and surface_prior must be positive finite values")
        self.k, self.surface_prior = k, surface_prior
        self.players: dict[str, Player] = defaultdict(Player)

    @staticmethod
    def probability(diff: float) -> float:
        z = max(-20.0, min(20.0, -diff / 400.0 * math.log(10.0)))
        return 1.0 / (1.0 + math.exp(z))

    def _features(self, match: Match) -> dict[str, float | str]:
        a, b = self.players[match.p1], self.players[match.p2]
        day, cutoff = match.day, match.day - timedelta(days=365)
        while a.history and a.history[0][0] < cutoff: a.history.popleft()
        while b.history and b.history[0][0] < cutoff: b.history.popleft()
        def summary(player: Player):
            rows = list(player.history)
            last90 = [x for x in rows if x[0] >= day - timedelta(days=90)]
            surface = [x for x in rows if x[2] == match.surface]
            return (len(rows), sum(x[1] for x in rows), len(last90),
                    sum(x[1] for x in last90),
                    sum((day-x[0]).days <= 30 for x in rows),
                    len(surface), sum(x[1] for x in surface))
        an,aw,a90,aw90,a30,asn,asw = summary(a)
        bn,bw,b90,bw90,b30,bsn,bsw = summary(b)
        rest_a = min(60,(day-a.last_day).days) if a.last_day and a.last_day < day else 60
        rest_b = min(60,(day-b.last_day).days) if b.last_day and b.last_day < day else 60
        sa, sb = a.surface_n.get(match.surface,0), b.surface_n.get(match.surface,0)
        wa, wb = sa/(sa+self.surface_prior), sb/(sb+self.surface_prior)
        if match.surface == "unknown": wa = wb = 0.0
        ra = a.elo + wa*(a.surface_rating(match.surface)-a.elo)
        rb = b.elo + wb*(b.surface_rating(match.surface)-b.elo)
        return {
            "elo_diff":a.elo-b.elo, "surface_elo_diff":ra-rb,
            "matches_a_log":math.log1p(a.total_n), "matches_b_log":math.log1p(b.total_n),
            "form365_a":(aw+5)/(an+10), "form365_b":(bw+5)/(bn+10),
            "form90_a":(aw90+2)/(a90+4), "form90_b":(bw90+2)/(b90+4),
            "surface_form365_a":(asw+2)/(asn+4), "surface_form365_b":(bsw+2)/(bsn+4),
            "matches30_diff":float(a30-b30), "rest_days_diff":float(rest_a-rest_b),
            "surface_matches_a_log":math.log1p(sa), "surface_matches_b_log":math.log1p(sb),
            "tour":match.tour, "surface":match.surface, "best_of_5":float(match.best_of==5),
        }

    def transform(self, matches: Iterable[Match]) -> list[FeatureRow]:
        ordered, output, i = validate(matches), [], 0
        while i < len(ordered):
            day, j = ordered[i].day, i
            while j < len(ordered) and ordered[j].day == day: j += 1
            batch = ordered[i:j]
            batch_features = [(m,self._features(m)) for m in batch]
            output.extend(FeatureRow(m,x) for m,x in batch_features)
            overall: dict[str,list[float]] = defaultdict(list)
            surface: dict[tuple[str,str],list[float]] = defaultdict(list)
            surface_base: dict[tuple[str,str],float] = {}
            for m,_ in batch_features:
                p1,p2 = self.players[m.p1],self.players[m.p2]
                y=float(m.actual)
                d=self.k*(y-self.probability(p1.elo-p2.elo))
                overall[m.p1].append(d); overall[m.p2].append(-d)
                if m.surface != "unknown":
                    k1,k2=(m.p1,m.surface),(m.p2,m.surface)
                    r1,r2=p1.surface_rating(m.surface),p2.surface_rating(m.surface)
                    ds=self.k*(y-self.probability(r1-r2))
                    surface[k1].append(ds); surface[k2].append(-ds)
                    surface_base[k1],surface_base[k2]=r1,r2
            # A player's multiple same-day matches each contribute a full K-factor update.
            for pid,deltas in overall.items(): self.players[pid].elo += sum(deltas)
            for (pid,surf),deltas in surface.items():
                player=self.players[pid]
                player.surface_elo[surf]=surface_base[(pid,surf)]+sum(deltas)
                player.surface_n[surf]=player.surface_n.get(surf,0)+len(deltas)
            for m,_ in batch_features:
                a,b=self.players[m.p1],self.players[m.p2]
                a.total_n+=1; b.total_n+=1
                a.history.append((day,m.actual,m.surface))
                b.history.append((day,1-m.actual,m.surface))
                a.last_day=day; b.last_day=day
            i=j
        return output

def build_features(matches: Iterable[Match]) -> list[FeatureRow]:
    return PrequentialElo().transform(matches)
