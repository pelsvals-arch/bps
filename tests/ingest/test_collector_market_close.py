from __future__ import annotations

from datetime import datetime, timedelta, timezone

from betdash.config import Settings
from betdash.db.repository import AdapterHealth, Repository
from betdash.ingest.collector import Collector
from betdash.normalize import EntityRegistry
from betdash.normalize.models import RawOdd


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


def test_poll_once_sets_market_close_from_last_pre_start_quote(tmp_path):
    now = datetime.now(timezone.utc)
    observed_at = now - timedelta(minutes=5)
    start_at = now - timedelta(minutes=1)
    raw = RawOdd(
        bookmaker="pari",
        source_event_id="ev1",
        sport="tennis",
        league="ATP",
        participants=("Djokovic N.", "Sinner J."),
        market="match_winner",
        outcome="p1",
        odds_decimal=2.0,
        observed_at=observed_at,
        is_live=False,
        start_at=start_at,
    )
    repo = Repository(str(tmp_path / "b.sqlite"))
    collector = Collector(Settings(), repo, [FakeAdapter([raw])], EntityRegistry({}))

    assert collector.poll_once() == 1

    event_uid = repo.events_for_resolution()[0].event_uid
    assert repo.market_close_at(event_uid) == observed_at
