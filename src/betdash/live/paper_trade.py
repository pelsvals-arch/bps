"""Paper-trading records for live value signals.

Signals are appended to a JSONL log, settled against the final match score and
summarized into staking metrics, so live edges can be validated before any real
money is involved.
"""

from __future__ import annotations

import json
import random
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class FinalMatch:
    """Final score of a match in player-1/player-2 orientation."""

    sets_p1: int
    sets_p2: int
    set_scores: tuple[tuple[int, int], ...]

    @property
    def total_games(self) -> int:
        return sum(a + b for a, b in self.set_scores)

    @property
    def margin(self) -> int:
        return sum(a - b for a, b in self.set_scores)


@dataclass(frozen=True)
class PaperSignal:
    """One recorded value signal."""

    recorded_at: str
    match_id: str
    player1: str
    player2: str
    market: str
    line: float | None
    side: str
    odds: float
    model_probability: float
    market_probability: float
    edge: float
    kelly_fraction: float
    set_index: int
    state: dict[str, Any] = field(default_factory=dict)
    status: str = "open"
    settled_at: str | None = None
    final_score: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PaperSignal:
        known = {item.name for item in fields(cls)}
        return cls(**{key: value for key, value in data.items() if key in known})

    @property
    def key(self) -> tuple[Any, ...]:
        return (
            self.match_id,
            self.market,
            self.line,
            self.side,
            self.set_index,
            json.dumps(self.state, sort_keys=True, default=str),
        )


def append_signals(path: str | Path, signals: Iterable[PaperSignal]) -> int:
    """Append signals to a JSONL log and return how many were written."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with target.open("a", encoding="utf-8") as handle:
        for signal in signals:
            handle.write(json.dumps(signal.as_dict(), ensure_ascii=False, default=str) + "\n")
            written += 1
        handle.flush()
    return written


def load_signals(path: str | Path) -> list[PaperSignal]:
    """Read a JSONL log, skipping malformed lines."""
    target = Path(path)
    if not target.exists():
        return []
    signals: list[PaperSignal] = []
    for line in target.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            signals.append(PaperSignal.from_dict(json.loads(line)))
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
    return signals


def final_match_from_entry(entry: Mapping[str, Any]) -> FinalMatch | None:
    """Build a final score from a Flashscore match entry.

    Only finished matches are accepted; the periods list holds every set.
    """
    if str(entry.get("status") or "").casefold() != "finished":
        return None
    periods = entry.get("periods") or []
    scores: list[tuple[int, int]] = []
    for period in periods:
        if not isinstance(period, Mapping):
            continue
        try:
            scores.append((int(period.get("home") or 0), int(period.get("away") or 0)))
        except (TypeError, ValueError):
            continue
    if not scores:
        return None
    try:
        sets_p1 = int(entry.get("home_score") or 0)
        sets_p2 = int(entry.get("away_score") or 0)
    except (TypeError, ValueError):
        sets_p1 = sum(1 for a, b in scores if a > b)
        sets_p2 = sum(1 for a, b in scores if b > a)
    return FinalMatch(sets_p1, sets_p2, tuple(scores))


def settle_signal(signal: PaperSignal, final: FinalMatch) -> str | None:
    """Settle one signal against a final score.

    Returns ``won``/``lost``/``void`` or ``None`` when the outcome cannot be
    determined (for example the needed set is not in the final score).
    """
    side = signal.side
    if signal.market == "match_winner":
        if final.sets_p1 == final.sets_p2:
            return None
        p1_won = final.sets_p1 > final.sets_p2
        won = p1_won if side == "home" else not p1_won
    elif signal.market == "set_winner":
        if signal.set_index >= len(final.set_scores):
            return "void"
        a, b = final.set_scores[signal.set_index]
        if a == b:
            return None
        won = a > b if side == "home" else b > a
    elif signal.market == "game_handicap" and signal.line is not None:
        covered = final.margin > -signal.line
        won = covered if side == "home" else not covered
    elif signal.market in {"set_total", "match_total"} and signal.line is not None:
        if signal.market == "set_total":
            if signal.set_index >= len(final.set_scores):
                return "void"
            a, b = final.set_scores[signal.set_index]
            total = a + b
        else:
            total = final.total_games
        over = total > signal.line
        won = over if side == "over" else not over
    else:
        return "void"
    return "won" if won else "lost"


def settle_records(
    records: Iterable[PaperSignal],
    finals: Mapping[str, FinalMatch],
    *,
    now: datetime | None = None,
) -> list[PaperSignal]:
    """Return records with open signals settled where a final score exists."""
    stamp = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    settled: list[PaperSignal] = []
    for record in records:
        final = finals.get(record.match_id) if record.status == "open" else None
        if final is None:
            settled.append(record)
            continue
        outcome = settle_signal(record, final)
        if outcome is None:
            settled.append(record)
            continue
        score = f"{final.sets_p1}-{final.sets_p2} " + " ".join(
            f"{a}-{b}" for a, b in final.set_scores
        )
        settled.append(
            replace(
                record,
                status=outcome,
                settled_at=stamp,
                final_score=score.strip(),
            )
        )
    return settled


def _match_clusters(settled: list[PaperSignal]) -> list[list[PaperSignal]] | None:
    """Group settled signals by match for clustered resampling.

    Several signals from one match share the same players, score path and
    price feed, so treating them as independent rows makes confidence
    intervals overconfident. Returns None when fewer than two distinct matches
    exist (the only sensible fallback there is per-signal resampling).
    """
    clusters: dict[str, list[PaperSignal]] = {}
    for index, item in enumerate(settled):
        key = item.match_id or f"__signal__{index}"
        clusters.setdefault(key, []).append(item)
    if len(clusters) < 2 or all(len(cluster) == 1 for cluster in clusters.values()):
        return None
    return list(clusters.values())


def _bootstrap_samples(
    settled: list[PaperSignal], *, samples: int, seed: int
) -> list[list[PaperSignal]]:
    """Draw deterministic bootstrap replicates, whole matches when available."""
    rng = random.Random(seed)
    clusters = _match_clusters(settled)
    draws: list[list[PaperSignal]] = []
    for _ in range(samples):
        if clusters is not None:
            chosen = [clusters[rng.randrange(len(clusters))] for _ in clusters]
            draws.append([item for cluster in chosen for item in cluster])
        else:
            draws.append([settled[rng.randrange(len(settled))] for _ in settled])
    return draws


def _bootstrap_roi_ci(
    settled: list[PaperSignal], bankroll: float, *, samples: int = 2000, seed: int = 7
) -> tuple[float, float] | None:
    """Percentile CI for ROI, resampling whole matches when possible."""
    if not settled:
        return None
    values: list[float] = []
    for sample in _bootstrap_samples(settled, samples=samples, seed=seed):
        staked = sum(item.kelly_fraction * bankroll for item in sample)
        pnl = sum(
            item.kelly_fraction * bankroll * (item.odds - 1.0)
            if item.status == "won"
            else -item.kelly_fraction * bankroll
            for item in sample
        )
        values.append(pnl / staked if staked else 0.0)
    values.sort()
    return values[int(0.025 * samples)], values[min(samples - 1, int(0.975 * samples))]


def _bootstrap_hit_rate_ci(
    settled: list[PaperSignal], *, samples: int = 2000, seed: int = 7
) -> tuple[float, float] | None:
    """Percentile CI for hit rate, resampling whole matches when possible."""
    if not settled:
        return None
    values: list[float] = []
    for sample in _bootstrap_samples(settled, samples=samples, seed=seed):
        values.append(sum(1 for item in sample if item.status == "won") / len(sample))
    values.sort()
    return values[int(0.025 * samples)], values[min(samples - 1, int(0.975 * samples))]


def _kelly_compounded(settled: list[PaperSignal], bankroll: float) -> dict[str, Any]:
    """Fractional-Kelly bankroll path (stake is ``kelly_fraction * balance``)."""
    start = max(float(bankroll), 0.0)
    balance = start
    peak = start
    max_drawdown_pct = 0.0
    bets = 0
    for item in settled:
        if balance <= 0.0:
            break
        bets += 1
        fraction = min(max(float(item.kelly_fraction), 0.0), 1.0)
        stake = balance * fraction
        if item.status == "won":
            balance += stake * (float(item.odds) - 1.0)
        else:
            balance -= stake
        peak = max(peak, balance)
        if peak > 0.0:
            max_drawdown_pct = max(max_drawdown_pct, (peak - balance) / peak)
    return {
        "bets": bets,
        "bankroll_start": round(start, 2),
        "final_bankroll": round(balance, 2),
        "growth_x": (balance / start) if start > 0.0 else None,
        "max_drawdown_pct": max_drawdown_pct,
        "busted": bool(start > 0.0 and balance <= 0.0),
    }


def summarize(records: Iterable[PaperSignal], bankroll: float = 1000.0) -> dict[str, Any]:
    """Staking summary: every settled signal risks ``kelly_fraction * bankroll``."""
    items = list(records)
    settled = [item for item in items if item.status in {"won", "lost"}]
    staked = sum(item.kelly_fraction * bankroll for item in settled)
    pnl = sum(
        item.kelly_fraction * bankroll * (item.odds - 1.0)
        if item.status == "won"
        else -item.kelly_fraction * bankroll
        for item in settled
    )
    equity = float(bankroll)
    peak = equity
    max_drawdown = 0.0
    for item in settled:
        stake = item.kelly_fraction * bankroll
        equity += stake * (item.odds - 1.0) if item.status == "won" else -stake
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)
    wins = sum(1 for item in settled if item.status == "won")
    by_market: dict[str, dict[str, float | int | None]] = {}
    for item in settled:
        bucket = by_market.setdefault(item.market, {"n": 0, "wins": 0, "staked": 0.0, "pnl": 0.0})
        stake = item.kelly_fraction * bankroll
        n = bucket.get("n")
        wins_n = bucket.get("wins")
        staked_n = bucket.get("staked")
        pnl_n = bucket.get("pnl")
        bucket["n"] = int(n) + 1 if isinstance(n, (int, float)) else 1
        bucket["wins"] = (int(wins_n) if isinstance(wins_n, (int, float)) else 0) + (
            1 if item.status == "won" else 0
        )
        bucket["staked"] = (float(staked_n) if isinstance(staked_n, (int, float)) else 0.0) + stake
        pnl_value = float(pnl_n) if isinstance(pnl_n, (int, float)) else 0.0
        bucket["pnl"] = pnl_value + (stake * (item.odds - 1.0) if item.status == "won" else -stake)
    for bucket in by_market.values():
        staked_v = bucket.get("staked")
        pnl_v = bucket.get("pnl")
        staked_f = float(staked_v) if isinstance(staked_v, (int, float)) else 0.0
        pnl_f = float(pnl_v) if isinstance(pnl_v, (int, float)) else 0.0
        bucket["roi"] = pnl_f / staked_f if staked_f else None

    by_edge: dict[str, dict[str, Any]] = {}
    for item in settled:
        label = "<0.1" if item.edge < 0.1 else "0.1-0.3" if item.edge < 0.3 else ">=0.3"
        bucket = by_edge.setdefault(
            label,
            {
                "n": 0,
                "wins": 0,
                "staked": 0.0,
                "pnl": 0.0,
                "edge_sum": 0.0,
                "model_sum": 0.0,
                "market_sum": 0.0,
            },
        )
        stake = item.kelly_fraction * bankroll
        bucket["n"] = int(bucket["n"]) + 1
        bucket["wins"] = int(bucket["wins"]) + (1 if item.status == "won" else 0)
        bucket["staked"] = float(bucket["staked"]) + stake
        bucket["pnl"] = float(bucket["pnl"]) + (
            stake * (item.odds - 1.0) if item.status == "won" else -stake
        )
        bucket["edge_sum"] = float(bucket["edge_sum"]) + item.edge
        bucket["model_sum"] = float(bucket["model_sum"]) + item.model_probability
        bucket["market_sum"] = float(bucket["market_sum"]) + item.market_probability
    for label in ("<0.1", "0.1-0.3", ">=0.3"):
        if label not in by_edge:
            continue
        bucket = by_edge[label]
        count = int(bucket["n"])
        bucket["avg_edge"] = float(bucket["edge_sum"]) / count
        bucket["avg_model_probability"] = float(bucket["model_sum"]) / count
        bucket["avg_market_probability"] = float(bucket["market_sum"]) / count
        staked_edge = float(bucket["staked"])
        bucket["roi"] = float(bucket["pnl"]) / staked_edge if staked_edge else None
        del bucket["edge_sum"], bucket["model_sum"], bucket["market_sum"]

    by_prior_source: dict[str, dict[str, Any]] = {}
    for item in settled:
        state = item.state
        source = (
            str(state.get("prior_source") or "unknown") if isinstance(state, Mapping) else "unknown"
        )
        bucket = by_prior_source.setdefault(
            source,
            {"n": 0, "wins": 0, "staked": 0.0, "pnl": 0.0},
        )
        stake = item.kelly_fraction * bankroll
        bucket["n"] = int(bucket["n"]) + 1
        bucket["wins"] = int(bucket["wins"]) + (1 if item.status == "won" else 0)
        bucket["staked"] = float(bucket["staked"]) + stake
        bucket["pnl"] = float(bucket["pnl"]) + (
            stake * (item.odds - 1.0) if item.status == "won" else -stake
        )
    for bucket in by_prior_source.values():
        bucket["roi"] = (
            float(bucket["pnl"]) / float(bucket["staked"]) if float(bucket["staked"]) else None
        )

    edges = [item.edge for item in items]
    return {
        "signals": len(items),
        "settled": len(settled),
        "open": sum(1 for item in items if item.status == "open"),
        "void": sum(1 for item in items if item.status == "void"),
        "wins": wins,
        "losses": len(settled) - wins,
        "hit_rate": wins / len(settled) if settled else None,
        "avg_edge": sum(edges) / len(edges) if edges else None,
        "avg_odds": sum(item.odds for item in settled) / len(settled) if settled else None,
        "max_drawdown": round(max_drawdown, 2),
        "max_drawdown_pct": max_drawdown / peak if peak > 0 else None,
        "bankroll": bankroll,
        "staked": round(staked, 2),
        "pnl": round(pnl, 2),
        "roi": pnl / staked if staked else None,
        "roi_ci95": _bootstrap_roi_ci(settled, bankroll),
        "hit_rate_ci95": _bootstrap_hit_rate_ci(settled),
        "bootstrap_unit": "match" if _match_clusters(settled) is not None else "signal",
        "kelly_compounded": _kelly_compounded(settled, bankroll),
        "by_market": by_market,
        "by_edge": by_edge,
        "by_prior_source": by_prior_source,
    }
