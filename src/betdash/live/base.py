"""Provider contract for live match progress/statistics sources.

These providers are separate from bookmaker odds adapters: they supply match
state/progress (score, period, stats) and must not be mapped to `RawOdd.bookmaker`
without explicit bookmaker attribution.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class LiveProvider(Protocol):
    """A live match-progress source.

    Implementations return plain dict rows for backward compatibility with the
    dashboard. Each row should include a ``source`` field identifying provenance.
    """

    name: str

    def fetch_live(self, sport: str) -> list[dict[str, Any]]:
        """Return current live rows for sport, or empty list on failure."""
        ...
