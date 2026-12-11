from __future__ import annotations

import math

from betdash.analytics.forecast_quality import market_pairs_by_year


def _event_rows(year: int, uid: str) -> list[dict[str, object]]:
    stamp = f"{year}-03-01T10:00:00Z"
    return [
        {
            "event_uid": uid,
            "outcome": "p1",
            "odds_decimal": 2.0,
            "actual": 1,
            "model_prob": 0.6,
            "event_start_at": stamp,
        },
        {
            "event_uid": uid,
            "outcome": "p2",
            "odds_decimal": 2.0,
            "actual": 0,
            "model_prob": 0.4,
            "event_start_at": stamp,
        },
    ]


def test_market_pairs_by_year_groups_events_by_start_year() -> None:
    rows = _event_rows(2024, "a") + _event_rows(2025, "b")

    grouped = market_pairs_by_year(rows)

    assert set(grouped) == {"2024", "2025"}
    assert len(grouped["2024"]) == 2
    assert all(math.isclose(pair[1], 0.5) for pair in grouped["2024"])


def test_market_pairs_by_year_buckets_missing_dates() -> None:
    rows = _event_rows(2024, "a")
    for row in rows:
        row.pop("event_start_at")

    assert set(market_pairs_by_year(rows)) == {"unknown"}


def test_market_pairs_by_year_buckets_unparsable_dates() -> None:
    rows = _event_rows(2024, "a")
    for row in rows:
        row["event_start_at"] = "not-a-date"

    assert set(market_pairs_by_year(rows)) == {"unknown"}
