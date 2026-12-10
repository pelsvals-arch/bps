from __future__ import annotations

from datetime import datetime, timedelta, timezone

from betdash.backtest.closing import _to_dt, refresh_closing_lines
from betdash.db.repository import Repository, Snapshot
from betdash.normalize.models import CanonicalEvent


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
