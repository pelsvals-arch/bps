"""Shared bounded backoff for bookmaker adapters."""

from __future__ import annotations


def reconnect_delay(error_count: int, base: float = 1.0, cap: float = 60.0) -> float:
    """Exponential backoff seconds for a failed adapter poll."""

    return min(cap, base * 2 ** max(0, error_count - 1))
