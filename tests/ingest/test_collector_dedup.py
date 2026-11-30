from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

from betdash.config import Settings
from betdash.db.repository import AdapterHealth, Repository, Snapshot
from betdash.ingest.collector import Collector
from betdash.normalize import EntityRegistry
from betdash.normalize.models import RawOdd

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def test_dedupe_uses_database_line_sentinel():
    a = Snapshot(
        event_uid="e",
        bookmaker="B",
        market="m",
        outcome="p1",
        line=None,
        odds_decimal=2.0,
        observed_at=NOW,
        source_event_id="s",
        adapter_version="v1",
    )
    b = replace(a, line=-1e308)
    assert Collector._dedupe_snapshots([a, b]) == [a]


def test_dedupe_ignores_source_event_id():
    a = Snapshot(
        event_uid="e",
        bookmaker="B",
        market="m",
        outcome="p1",
        odds_decimal=2.0,
        observed_at=NOW,
        source_event_id="s1",
        adapter_version="v1",
    )
    b = replace(a, source_event_id="s2")
    assert Collector._dedupe_snapshots([a, b]) == [a]


class FakeAdapter:
    bookmaker = "pari"
    adapter_version = "fake/1"

    def __init__(self, rows: list[RawOdd]):
        self.rows = rows

    def fetch_snapshot(self):
        return list(self.rows)

    def health(self):
        return AdapterHealth(
            bookmaker=self.bookmaker,
            status="ok",
            last_success=None,
            error_count=0,
            adapter_version=self.adapter_version,
        )


def test_poll_once_attaches_run_id_and_payload_hash(tmp_path):
    raw = RawOdd(
        bookmaker="pari",
        source_event_id="ev1",
        sport="tennis",
        league="ATP",
        participants=("Djokovic N.", "Sinner J."),
        market="match_winner",
        outcome="p1",
        odds_decimal=2.0,
        observed_at=NOW,
        is_live=False,
        start_at=NOW,
    )
    repo = Repository(str(tmp_path / "b.sqlite"))
    registry = EntityRegistry({})
    collector = Collector(Settings(), repo, [FakeAdapter([raw])], registry)

    assert collector.poll_once(run_id="run-x") == 1

    event_uid = repo.events_for_resolution()[0].event_uid
    snapshot = repo.last_snapshots(event_uid)[0]
    assert snapshot.run_id == "run-x"
    assert snapshot.payload_hash
    assert snapshot.market_version == "fake/1"
