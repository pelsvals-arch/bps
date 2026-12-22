"""Consensus benchmark probabilities across bookmakers.

De-vig and consensus are benchmarks, not truth. Signals with fewer than
``MIN_CONSENSUS_SOURCES`` qualifying sources have zero benchmark coverage.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from statistics import median

from betdash.db.repository import Snapshot
from betdash.markets.de_vig import devig_probs, is_sane_book

logger = logging.getLogger(__name__)

# Several bookmaker labels can be served by one price feed. Pari, Fonbet and
# Bettery all expose the same ``/events/list`` payload (verified: identical
# adapter payload hashes and 99.9 % identical prices), so counting them as
# three independent books would triple-count one source. Group them.
SOURCE_GROUPS: dict[str, str] = {
    "pari": "json_family",
    "fonbet": "json_family",
    "bettery": "json_family",
}
# A single independent source is enough for a de-vigged benchmark; callers
# that need cross-book agreement can still inspect the returned coverage.
MIN_CONSENSUS_SOURCES = 1
# Books that stopped updating must not set the fair price. Callers that pass
# ``max_age_hours`` drop snapshots older than the window before de-vigging.
CONSENSUS_MAX_AGE_HOURS = 24.0


def source_of(bookmaker: str) -> str:
    """Return the independent price source behind a bookmaker label."""
    key = bookmaker.strip().casefold()
    return SOURCE_GROUPS.get(key, key)


def consensus_prob(
    snapshots: list[Snapshot],
    outcome: str,
    *,
    method: str = "proportional",
    max_age_hours: float | None = None,
    reference_time: datetime | None = None,
) -> tuple[float, int]:
    """Return (consensus probability, coverage) for an outcome.

    Snapshots are grouped by independent source (see ``SOURCE_GROUPS``), not by
    bookmaker label. Each source is de-vigged separately within one
    (market, line) group using the latest snapshot per outcome. The benchmark is
    the median of per-source de-vigged probabilities. Only sources with at
    least two outcomes present in that group are included. Coverage is the
    number of qualifying sources. If several groups contain the outcome, the
    first qualifying group in input order is used; callers should pass
    snapshots for one market/line. When coverage is below
    ``MIN_CONSENSUS_SOURCES``, returns ``(0.0, coverage)``.

    When ``max_age_hours`` is set, snapshots older than ``reference_time``
    (default: the newest snapshot time) minus that window are dropped first,
    so a book that stopped updating cannot keep setting the benchmark.
    """
    prob, coverage, _books = _consensus(
        snapshots,
        outcome,
        method=method,
        max_age_hours=max_age_hours,
        reference_time=reference_time,
    )
    return prob, coverage


def consensus_detail(
    snapshots: list[Snapshot],
    outcome: str,
    *,
    method: str = "proportional",
    max_age_hours: float | None = None,
    reference_time: datetime | None = None,
) -> dict[str, float | int]:
    """Return probability, independent source count and bookmaker label count.

    ``sources`` counts independent price feeds (see ``SOURCE_GROUPS``);
    ``books`` counts the distinct fresh bookmaker labels behind those feeds.
    They differ when one feed is exposed under several labels
    (pari/fonbet/bettery).
    """
    prob, sources, books = _consensus(
        snapshots,
        outcome,
        method=method,
        max_age_hours=max_age_hours,
        reference_time=reference_time,
    )
    return {"prob": prob, "sources": sources, "books": books}


def _consensus(
    snapshots: list[Snapshot],
    outcome: str,
    *,
    method: str = "proportional",
    max_age_hours: float | None = None,
    reference_time: datetime | None = None,
) -> tuple[float, int, int]:
    if max_age_hours is not None:
        reference = reference_time
        if reference is None:
            times = [
                snap.observed_at
                for snap in snapshots
                if isinstance(getattr(snap, "observed_at", None), datetime)
            ]
            if times:
                reference = max(times)
        if isinstance(reference, datetime):
            cutoff = reference - timedelta(hours=float(max_age_hours))
            fresh: list[Snapshot] = []
            for snap in snapshots:
                observed = getattr(snap, "observed_at", None)
                if not isinstance(observed, datetime):
                    continue
                try:
                    if observed >= cutoff:
                        fresh.append(snap)
                except TypeError:
                    fresh.append(snap)
            snapshots = fresh

    by_market_line: dict[tuple[str, float | None], dict[str, list[Snapshot]]] = {}
    for snap in snapshots:
        group = by_market_line.setdefault((snap.market, snap.line), {})
        group.setdefault(source_of(str(snap.bookmaker)), []).append(snap)

    probs: list[float] = []
    coverage = 0
    best_coverage = 0
    books = 0
    best_books = 0
    for by_source in by_market_line.values():
        group_probs: list[float] = []
        group_coverage = 0
        group_books: set[str] = set()
        for source_snaps in by_source.values():
            # Latest snapshot per outcome across every book of this source.
            latest_by_outcome: dict[str, Snapshot] = {}
            for snap in source_snaps:
                prev = latest_by_outcome.get(snap.outcome)
                if prev is None or snap.observed_at >= prev.observed_at:
                    latest_by_outcome[snap.outcome] = snap

            if len(latest_by_outcome) < 2:
                continue
            if outcome not in latest_by_outcome:
                continue

            outcomes = list(latest_by_outcome.keys())
            odds = [latest_by_outcome[o].odds_decimal for o in outcomes]
            if not is_sane_book(odds):
                logger.debug(
                    "consensus: implausible overround for source=%s",
                    source_snaps[0].bookmaker if source_snaps else "?",
                )
                continue
            try:
                devigged = devig_probs(odds, method=method)
            except Exception:
                logger.debug(
                    "consensus: de-vig failed for source=%s",
                    source_snaps[0].bookmaker if source_snaps else "?",
                    exc_info=True,
                )
                continue
            outcome_prob = devigged[outcomes.index(outcome)]
            if not (0.0 <= outcome_prob <= 1.0):
                continue
            group_probs.append(float(outcome_prob))
            group_coverage += 1
            for snap in source_snaps:
                label = str(getattr(snap, "bookmaker", "") or "").strip().casefold()
                if label:
                    group_books.add(label)

        best_coverage = max(best_coverage, group_coverage)
        best_books = max(best_books, len(group_books))
        if group_coverage >= MIN_CONSENSUS_SOURCES:
            probs = group_probs
            coverage = group_coverage
            books = len(group_books)
            break

    if coverage < MIN_CONSENSUS_SOURCES:
        return 0.0, max(coverage, best_coverage), books or best_books
    return float(median(probs)), coverage, books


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
