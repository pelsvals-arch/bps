from __future__ import annotations

import tracemalloc
from datetime import datetime, timedelta, timezone

from betdash.backtest.closing import _to_dt, refresh_closing_lines
from betdash.db.repository import Repository, Snapshot
from betdash.normalize.models import CanonicalEvent


def _event(repo: Repository, uid: str, start: datetime) -> None:
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid=uid,
            sport="tennis",
            league="ATP",
            participant_ids=("a", "b"),
            start_at=start,
            mapping_confidence=1.0,
        )
    )


def _snapshot(
    uid: str, book: str, odds: float, observed: datetime, outcome: str = "p1"
) -> Snapshot:
    return Snapshot(
        event_uid=uid,
        bookmaker=book,
        market="match_winner",
        outcome=outcome,
        odds_decimal=odds,
        observed_at=observed,
        source_event_id=f"{uid}-{book}",
        adapter_version="v1",
    )


def test_refresh_closing_lines_picks_max_pre_start(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    start = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="e1",
            sport="tennis",
            league="ATP",
            participant_ids=("a", "b"),
            start_at=start,
            mapping_confidence=1.0,
        )
    )
    snaps = [
        Snapshot(
            event_uid="e1",
            bookmaker="b1",
            market="match_winner",
            outcome="p1",
            odds_decimal=2.0,
            observed_at=start - timedelta(minutes=30),
            source_event_id="s1",
            adapter_version="v1",
        ),
        Snapshot(
            event_uid="e1",
            bookmaker="b2",
            market="match_winner",
            outcome="p1",
            odds_decimal=2.2,
            observed_at=start - timedelta(minutes=10),
            source_event_id="s2",
            adapter_version="v1",
        ),
        Snapshot(
            event_uid="e1",
            bookmaker="b3",
            market="match_winner",
            outcome="p1",
            odds_decimal=3.0,
            observed_at=start + timedelta(minutes=1),
            source_event_id="s3",
            adapter_version="v1",
        ),  # post-start ignored
    ]
    repo.save_snapshots(snaps)
    n = refresh_closing_lines(repo, close_window_minutes=60)
    assert n == 1
    with repo.connection() as conn:
        row = conn.execute(
            "SELECT odds_closing, bookmaker FROM closing_lines WHERE event_uid='e1'"
        ).fetchone()
    assert row["odds_closing"] == 2.2
    assert row["bookmaker"] == "b2"


def test_to_dt_handles_none_and_garbage():
    assert _to_dt(None) is None
    assert _to_dt("garbage") is None
    naive = datetime(2026, 1, 1, 12)
    assert _to_dt(naive) == naive.replace(tzinfo=timezone.utc)


def test_refresh_closing_lines_returns_zero_when_nothing_qualifies(tmp_path, caplog):
    repo = Repository(str(tmp_path / "empty.sqlite"))
    start = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="e1",
            sport="tennis",
            league="ATP",
            participant_ids=("a", "b"),
            start_at=start,
            mapping_confidence=1.0,
        )
    )
    observed = start - timedelta(minutes=10)
    repo.save_snapshots(
        [
            Snapshot(
                event_uid="e1",
                bookmaker="b1",
                market="match_winner",
                outcome="p1",
                odds_decimal=1.0,
                observed_at=observed,
                source_event_id="s1",
                adapter_version="v1",
            ),
            Snapshot(
                event_uid="ghost",
                bookmaker="b1",
                market="match_winner",
                outcome="p1",
                odds_decimal=2.0,
                observed_at=observed,
                source_event_id="s2",
                adapter_version="v1",
            ),
        ]
    )

    with caplog.at_level("WARNING"):
        written = refresh_closing_lines(repo)

    assert written == 0
    assert "No closing lines found" in caplog.text
    with repo.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM closing_lines").fetchone()[0] == 0


def test_refresh_closing_lines_skips_non_finite_odds(tmp_path):
    repo = Repository(str(tmp_path / "non-finite.sqlite"))
    start = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="e1",
            sport="tennis",
            league="ATP",
            participant_ids=("a", "b"),
            start_at=start,
            mapping_confidence=1.0,
        )
    )
    repo.save_snapshots(
        [
            Snapshot(
                event_uid="e1",
                bookmaker="b1",
                market="match_winner",
                outcome="p1",
                odds_decimal=float("inf"),
                observed_at=start - timedelta(minutes=10),
                source_event_id="s1",
                adapter_version="v1",
            )
        ]
    )

    assert refresh_closing_lines(repo) == 0
    with repo.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM closing_lines").fetchone()[0] == 0


def test_refresh_closing_lines_prefers_primary_and_keeps_per_book_best(tmp_path):
    repo = Repository(str(tmp_path / "windows.sqlite"))
    start = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    _event(repo, "e1", start)
    repo.save_snapshots(
        [
            # fallback-only window (between 24h and 1h before start)
            _snapshot("e1", "b1", 2.0, start - timedelta(minutes=120)),
            _snapshot("e1", "b1", 2.6, start - timedelta(minutes=150)),
            _snapshot("e1", "b2", 3.4, start - timedelta(minutes=200)),
            # primary window wins over any fallback price
            _snapshot("e1", "b3", 2.1, start - timedelta(minutes=5)),
            _snapshot("e1", "b2", 2.4, start - timedelta(minutes=10)),
            # too old: outside the 24h fallback window
            _snapshot("e1", "b4", 9.9, start - timedelta(hours=25)),
        ]
    )

    assert refresh_closing_lines(repo, close_window_minutes=60) == 1
    with repo.connection() as conn:
        closing = conn.execute(
            "SELECT odds_closing, bookmaker FROM closing_lines WHERE event_uid='e1'"
        ).fetchone()
        per_book = conn.execute(
            "SELECT bookmaker, odds_closing FROM closing_lines_book "
            "WHERE event_uid='e1' ORDER BY bookmaker"
        ).fetchall()
    assert (closing["odds_closing"], closing["bookmaker"]) == (2.4, "b2")
    assert [(row["bookmaker"], row["odds_closing"]) for row in per_book] == [
        ("b1", 2.6),
        ("b2", 2.4),
        ("b3", 2.1),
    ]


def test_refresh_closing_lines_breaks_price_ties_by_earliest_observation(tmp_path):
    repo = Repository(str(tmp_path / "ties.sqlite"))
    start = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    _event(repo, "e1", start)
    repo.save_snapshots(
        [
            _snapshot("e1", "late", 2.5, start - timedelta(minutes=20)),
            _snapshot("e1", "early", 2.5, start - timedelta(minutes=30)),
        ]
    )

    assert refresh_closing_lines(repo) == 1
    with repo.connection() as conn:
        row = conn.execute("SELECT bookmaker FROM closing_lines WHERE event_uid='e1'").fetchone()
    assert row["bookmaker"] == "early"


def test_refresh_closing_lines_does_not_materialize_snapshots(tmp_path):
    repo = Repository(str(tmp_path / "memory.sqlite"))
    start = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    event_count, per_event = 200, 500
    with repo.connection() as conn:
        conn.executemany(
            "INSERT INTO canonical_events"
            "(event_uid, sport, league, participant_ids, start_at, mapping_confidence)"
            " VALUES (?,?,?,?,?,?)",
            [
                (f"e{i}", "tennis", "ATP", '["a","b"]', start.isoformat(), 1.0)
                for i in range(event_count)
            ],
        )
        conn.executemany(
            "INSERT INTO odds_snapshots"
            "(event_uid, bookmaker, market, outcome, odds_decimal, observed_at, is_live,"
            " adapter_version) VALUES (?,?,?,?,?,?,?,?)",
            [
                (
                    f"e{i}",
                    "b1",
                    "match_winner",
                    "p1",
                    2.0 + (j % 7) * 0.01,
                    (start - timedelta(minutes=j % 600)).isoformat(),
                    0,
                    "v1",
                )
                for i in range(event_count)
                for j in range(per_event)
            ],
        )
        conn.commit()

    tracemalloc.start()
    try:
        written = refresh_closing_lines(repo)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert written == event_count
    # Loading the 100k snapshot rows into Python costs tens of MiB and, at the
    # production row count, is what pushed the worker past its 4G cgroup limit.
    assert peak < 12_000_000
