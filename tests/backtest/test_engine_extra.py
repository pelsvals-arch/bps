from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from betdash.backtest.engine import BacktestEngine, _normalize_dt, _to_dt
from betdash.db.repository import Snapshot

NOW = datetime(2026, 12, 7, tzinfo=timezone.utc)


def _snap(
    event_uid: str = "E1",
    bookmaker: str = "B1",
    market: str = "match_winner",
    outcome: str = "p1",
    odds: float = 2.0,
    observed_at: datetime = NOW,
    is_live: bool = False,
) -> Snapshot:
    return Snapshot(
        event_uid=event_uid,
        bookmaker=bookmaker,
        market=market,
        outcome=outcome,
        odds_decimal=odds,
        observed_at=observed_at,
        source_event_id="",
        adapter_version="v1",
        is_live=is_live,
        source_url=None,
    )


class _Cursor:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def fetchall(self) -> list[dict]:
        return self._rows


class _Conn:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def execute(self, *args: object, **kwargs: object) -> _Cursor:
        return _Cursor(self._rows)

    def __enter__(self) -> "_Conn":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class FakeRepo:
    def __init__(self, events: list = [], rows: list[dict] = [], results: list[dict] = []) -> None:
        self._events = list(events)
        self._rows = list(rows)
        self._results = list(results)

    def events_for_resolution(self) -> list:
        return self._events

    def market_close_at(self, event_uid: str) -> datetime | None:
        return None

    def connection(self, *args: object, **kwargs: object) -> _Conn:
        return _Conn(self._rows)

    def results(self) -> list[dict]:
        return self._results


class FakeModel:
    def fit(self, rows: list[dict]) -> "FakeModel":
        return self

    def predict_prob(self, row: dict) -> float:
        return 0.5


def _engine(repo: FakeRepo | None = None, **kwargs: object) -> BacktestEngine:
    return BacktestEngine(repo or FakeRepo(), FakeModel(), **kwargs)  # type: ignore[arg-type]


def test_to_dt_handles_none_datetimes_and_naive_strings() -> None:
    assert _to_dt(None) is None
    assert _to_dt(NOW) is NOW
    assert _to_dt("2026-01-01T00:00:00").tzinfo == timezone.utc


def test_normalize_dt_assumes_utc_for_naive_values() -> None:
    naive = datetime(2026, 1, 1)
    assert _normalize_dt(naive).tzinfo == timezone.utc
    assert _normalize_dt(NOW) is NOW


def test_run_with_zero_test_window_stops_after_first_window() -> None:
    engine = _engine(test_window=timedelta(0))
    report = engine.run(NOW, NOW + timedelta(days=1))
    assert report.predictions == []


def test_events_skip_other_sports_and_normalize_close() -> None:
    repo = FakeRepo(
        events=[
            SimpleNamespace(
                event_uid="F1",
                sport="football",
                league="X",
                participant_ids=(),
                start_at=NOW,
            ),
            SimpleNamespace(
                event_uid="E1",
                sport="tennis",
                league="ATP",
                participant_ids=("A", "B"),
                start_at=NOW,
            ),
        ]
    )
    events = _engine(repo)._events("tennis")
    assert set(events) == {"E1"}
    assert events["E1"]["market_close_at"] is None


def test_snapshots_skip_rows_without_observed_at() -> None:
    valid = {
        "event_uid": "E1",
        "bookmaker": "B1",
        "market": "match_winner",
        "outcome": "p1",
        "odds_decimal": 2.0,
        "observed_at": "2026-12-07T00:00:00+00:00",
        "source_event_id": None,
        "source_url": None,
        "adapter_version": "v1",
        "is_live": 0,
    }
    invalid = dict(valid, observed_at=None)
    snaps = _engine(FakeRepo(rows=[invalid, valid]))._snapshots()
    assert len(snaps) == 1
    assert snaps[0].source_event_id == ""


def test_candidate_rows_skip_live_events_without_snapshots_and_missing_prices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = NOW + timedelta(hours=3)
    events = {
        "E1": {"start_at": start, "participant_ids": ("A", "B"), "league": "ATP"},
        "E2": {"start_at": start, "participant_ids": ("A", "B"), "league": "ATP"},
    }
    snapshots = [
        _snap(is_live=True),
        _snap(event_uid="E1", bookmaker="B1", outcome="p1"),
        _snap(event_uid="E1", bookmaker="B1", outcome="p2"),
        _snap(event_uid="E1", bookmaker="B2", outcome="p1"),
        _snap(event_uid="E1", bookmaker="B2", outcome="p2"),
    ]
    rows = _engine()._candidate_rows(
        events,
        snapshots,
        {},
        NOW,
        NOW + timedelta(days=1),
        include_actual=False,
    )
    assert {row["event_uid"] for row in rows} == {"E1"}
    assert len(rows) == 2

    monkeypatch.setattr("betdash.backtest.engine.best_price", lambda snaps, outcome: None)
    assert (
        _engine()._candidate_rows(
            events, snapshots, {}, NOW, NOW + timedelta(days=1), include_actual=False
        )
        == []
    )


def test_actual_for_row_edge_branches() -> None:
    engine = _engine()
    base = {
        "event_uid": "E1",
        "market": "match_winner",
        "outcome": "p1",
        "participant_ids": ("A", "B"),
    }
    assert engine._actual_for_row(base, None) is None
    assert engine._actual_for_row(dict(base, outcome="p3"), {"participant_a": "A"}) is None
    assert engine._actual_for_row(dict(base, market="total_games"), {"participant_a": "A"}) is None
    assert engine._actual_for_row(base, {"participant_a": "", "participant_b": "B"}) is None
    assert engine._actual_for_row(base, {"participant_a": "A", "participant_b": "B"}) is None
    assert (
        engine._actual_for_row(base, {"participant_a": "C", "participant_b": "D", "score": "6-4"})
        is None
    )


def test_actual_for_row_uses_prefixed_names_and_reversed_order() -> None:
    engine = _engine()
    row = {
        "event_uid": "E1",
        "market": "match_winner",
        "outcome": "p1",
        "participant_ids": ("name:A", "unresolved:B"),
    }
    result = {
        "participant_a": "A",
        "participant_b": "B",
        "score": "6-4 6-3",
        "participant_ids": (),
    }
    assert engine._actual_for_row(row, result) == 1

    reversed_row = dict(row, outcome="p2", participant_ids=("A", "B"))
    reversed_result = {
        "participant_a": "B",
        "participant_b": "A",
        "score": "6-4 6-3",
    }
    # B is participant_a and won, so p2 (B in our ordering) is the winner.
    assert engine._actual_for_row(reversed_row, reversed_result) == 1


def test_winner_side_from_score_parses_numeric_scores() -> None:
    assert BacktestEngine.winner_side_from_score("1") is None
    assert BacktestEngine.winner_side_from_score("6-4 3-6 7-5") == "left"
    assert BacktestEngine.winner_side_from_score("6-4 4-6") is None
    assert BacktestEngine.winner_side_from_score("6-4 3-6") == "right"
    assert BacktestEngine.winner_side_from_score("4-6 3-6") == "right"


def test_clv_requires_close_snapshots_and_one_bookmaker() -> None:
    close_at = NOW
    row = {
        "event_uid": "E1",
        "market": "match_winner",
        "outcome": "p1",
        "odds_decimal": 2.0,
        "market_close_at": close_at,
    }
    engine = _engine()
    assert engine._clv(row, []) is None

    earlier = [_snap(observed_at=NOW - timedelta(minutes=5))]
    assert engine._clv(row, earlier) is None

    one_book = [_snap(bookmaker="B1"), _snap(bookmaker="B1", outcome="p2")]
    assert engine._clv(row, one_book) == pytest.approx(0.0, abs=1e-6)

    two_books = [
        _snap(bookmaker="B1"),
        _snap(bookmaker="B1", outcome="p2"),
        _snap(bookmaker="B2"),
        _snap(bookmaker="B2", outcome="p2"),
    ]
    assert engine._clv(row, two_books) == pytest.approx(0.0, abs=1e-6)
