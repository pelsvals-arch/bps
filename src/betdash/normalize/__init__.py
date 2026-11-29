"""Canonical data contract and entity/market normalization."""

from betdash.normalize.models import CanonicalEvent, MarketMapping, RawOdd
from betdash.normalize.registry import (
    MVP_SPORTS,
    EntityRegistry,
    canon_market,
    canon_market_mapping,
    canon_sport,
    canonical_outcome,
    normalize_event,
    normalize_name,
)

__all__ = [
    "MVP_SPORTS",
    "canon_sport",
    "CanonicalEvent",
    "EntityRegistry",
    "MarketMapping",
    "RawOdd",
    "canon_market",
    "canon_market_mapping",
    "canonical_outcome",
    "normalize_event",
    "normalize_name",
]
