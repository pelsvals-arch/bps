from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

from betdash.analytics.forecast_quality import (
    _coverage,
    _coverage_split,
    _event_year,
    _is_neutral_fallback,
    market_pairs_by_year,
)


class _FakeRepo:
    def __init__(self, totals):
        self._totals = totals

    @contextmanager
    def connection(self):
        totals = self._totals
        yield SimpleNamespace(execute=lambda sql: SimpleNamespace(fetchall=lambda: totals))


def test_coverage_skips_unparseable_and_nonfinite_clv():
    repo = _FakeRepo([{"market": "match_winner", "n": 4}])
    rows = [
        {"market": "match_winner", "clv": "oops"},
        {"market": "match_winner", "clv": float("nan")},
        {"market": "match_winner", "clv": "0.02"},
        {"market": "match_winner", "clv": None},
    ]

    result = _coverage(repo, rows)

    market = result["by_market"]["match_winner"]
    assert market["n_predictions"] == 4
    assert market["n_settled"] == 4
    assert market["clv_n"] == 1
    assert market["clv_avg"] == 0.02


def test_event_year_unknown_and_valid():
    assert _event_year({"event_start_at": "2026-03-01T00:00:00"}) == "2026"
    assert _event_year({}) == "unknown"
    assert _event_year({"event_start_at": "20"}) == "unknown"
    assert _event_year({"event_start_at": "abcd-01-01"}) == "unknown"
    assert _event_year({"event_start_at": None}) == "unknown"


def test_coverage_split_tolerates_bad_coverage_and_clv():
    rows = [
        {"market_coverage": "high", "clv": 0.05},
        {"market_coverage": 3, "clv": "oops"},
        {"market_coverage": 2, "clv": float("inf")},
        {"market_coverage": 1, "clv": -0.01},
        {"market_coverage": 0, "clv": None},
    ]

    result = _coverage_split(rows)

    # "high" coverage fails int() -> treated as 0 -> lt_2 bucket with 0.05.
    assert result["coverage_lt_2"] == {"clv_n": 2, "clv_avg": (0.05 + -0.01) / 2}
    assert result["coverage_ge_2"] == {"clv_n": 0, "clv_avg": None}


def test_is_neutral_fallback_matrix():
    assert _is_neutral_fallback({}) is False
    assert _is_neutral_fallback({"model_prob": None}) is False
    assert _is_neutral_fallback({"model_prob": "oops"}) is False
    assert _is_neutral_fallback({"model_prob": 0.7}) is False
    assert _is_neutral_fallback({"model_prob": 0.5}) is True
    assert _is_neutral_fallback({"model_prob": 0.5, "raw_model_prob": 0.5}) is True
    assert _is_neutral_fallback({"model_prob": 0.5, "raw_model_prob": "oops"}) is False
    assert _is_neutral_fallback({"model_prob": 0.5, "raw_model_prob": 0.9}) is False
    assert _is_neutral_fallback({"model_prob": 0.5, "prediction_market_prob": 0.6}) is False
    assert _is_neutral_fallback({"model_prob": 0.5, "market_coverage": 2}) is False
    assert _is_neutral_fallback({"model_prob": 0.5, "market_coverage": "high"}) is False
    assert _is_neutral_fallback({"model_prob": 0.5, "market_coverage": 0}) is True


def test_market_pairs_by_year_groups_unknown_year():
    rows = [
        {
            "event_uid": "e1",
            "market": "match_winner",
            "line": None,
            "outcome": "p1",
            "odds_decimal": 2.0,
            "model_prob": 0.6,
            "actual": 1,
        },
        {
            "event_uid": "e1",
            "market": "match_winner",
            "line": None,
            "outcome": "p2",
            "odds_decimal": 2.0,
            "model_prob": 0.4,
            "actual": 0,
        },
    ]

    grouped = market_pairs_by_year(rows)

    assert set(grouped) == {"unknown"}
    assert len(grouped["unknown"]) == 2
