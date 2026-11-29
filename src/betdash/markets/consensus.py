"""Consensus benchmark probabilities across bookmakers.

De-vig and consensus are benchmarks, not truth. Signals with fewer than two
qualifying books have zero benchmark coverage.
"""

from __future__ import annotations

import logging
from statistics import median

from betdash.db.repository import Snapshot
from betdash.markets.de_vig import implied_probs

logger = logging.getLogger(__name__)


def consensus_prob(snapshots: list[Snapshot], outcome: str) -> tuple[float, int]:
    """Return (consensus probability, coverage) for an outcome.

    Each bookmaker is de-vigged separately within one (market, line) group.
    The benchmark is the median of per-bookmaker de-vigged probabilities.
    Only books with at least two outcomes present in that group are included.
    Coverage is the number of qualifying books. If several groups contain the
    outcome, the first qualifying group in input order is used; callers should
    pass snapshots for one market/line. When coverage < 2, returns
    ``(0.0, coverage)``.
    """
    by_market_line: dict[tuple[str, float | None], dict[str, list[Snapshot]]] = {}
    for snap in snapshots:
        group = by_market_line.setdefault((snap.market, snap.line), {})
        group.setdefault(snap.bookmaker, []).append(snap)

    probs: list[float] = []
    coverage = 0
    best_coverage = 0
    for by_book in by_market_line.values():
        group_probs: list[float] = []
        group_coverage = 0
        for book_snaps in by_book.values():
            # Latest snapshot per outcome for this bookmaker and market/line.
            latest_by_outcome: dict[str, Snapshot] = {}
            for snap in book_snaps:
                prev = latest_by_outcome.get(snap.outcome)
                if prev is None or snap.observed_at >= prev.observed_at:
                    latest_by_outcome[snap.outcome] = snap

            if len(latest_by_outcome) < 2:
                continue
            if outcome not in latest_by_outcome:
                continue

            outcomes = list(latest_by_outcome.keys())
            odds = [latest_by_outcome[o].odds_decimal for o in outcomes]
            try:
                devigged = implied_probs(odds)
            except Exception:
                logger.debug(
                    "consensus: de-vig failed for bookmaker=%s",
                    book_snaps[0].bookmaker if book_snaps else "?",
                    exc_info=True,
                )
                continue
            outcome_prob = devigged[outcomes.index(outcome)]
            if not (0.0 <= outcome_prob <= 1.0):
                continue
            group_probs.append(float(outcome_prob))
            group_coverage += 1

        best_coverage = max(best_coverage, group_coverage)
        if group_coverage >= 2:
            probs = group_probs
            coverage = group_coverage
            break

    if coverage < 2:
        return 0.0, max(coverage, best_coverage)
    return float(median(probs)), coverage


def best_price(snapshots: list[Snapshot], outcome: str) -> float | None:
    """Return the maximum available decimal odds for an outcome, or None."""
    prices = [snap.odds_decimal for snap in snapshots if snap.outcome == outcome]
    if not prices:
        return None
    return max(prices)


def clv_included(has_close_snapshot: bool) -> bool:
    """CLV uses consensus at market_close_at.

    No closing snapshot means the signal is excluded from CLV but kept in
    other metrics. This helper encodes that rule for downstream consumers.
    """

    return bool(has_close_snapshot)
