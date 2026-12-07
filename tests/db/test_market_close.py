from __future__ import annotations

from datetime import datetime, timedelta, timezone

from betdash.db.repository import Repository, Snapshot
from betdash.normalize.models import CanonicalEvent

START = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def _event(repo: Repository, event_uid: str, start_at: datetime) -> None:
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid=event_uid,
            sport="tennis",
            league="ATP",
            participant_ids=("a", "b"),
            start_at=start_at,
            mapping_confidence=1.0,
        )
    )


def _snapshot(event_uid: str, observed_at: datetime, odds: float = 2.0) -> Snapshot:
    return Snapshot(
        event_uid=event_uid,
        bookmaker="pari",
        market="match_winner",
        outcome="p1",
        odds_decimal=odds,
        observed_at=observed_at,
        source_event_id="s",
        adapter_version="v1",
    )


def test_close_uses_latest_pre_start_snapshot_and_never_overwrites(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    _event(repo, "e1", START)
    repo.save_snapshots(
        [
            _snapshot("e1", START - timedelta(minutes=30)),
            _snapshot("e1", START - timedelta(minutes=5)),
            _snapshot("e1", START + timedelta(minutes=2)),
        ]
    )

    assert repo.close_markets_for_started_events(START + timedelta(hours=1)) == 1
    assert repo.market_close_at("e1") == START - timedelta(minutes=5)

    # A later pre-start quote arriving after the close was recorded must not
    # move the close time: it is set once.
    repo.save_snapshots([_snapshot("e1", START - timedelta(minutes=1))])
    assert repo.close_markets_for_started_events(START + timedelta(hours=2)) == 0
    assert repo.market_close_at("e1") == START - timedelta(minutes=5)


def test_close_ignores_future_events_and_events_without_pre_start_quotes(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    future = START + timedelta(days=2)
    _event(repo, "future", future)
    _event(repo, "no-quotes", START)
    repo.save_snapshots([_snapshot("future", START)])

    assert repo.close_markets_for_started_events(START + timedelta(hours=1)) == 0
    assert repo.market_close_at("future") is None
    assert repo.market_close_at("no-quotes") is None
