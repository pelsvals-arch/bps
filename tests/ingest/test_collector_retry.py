from datetime import datetime, timezone

from betdash import ingest
from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.ingest.collector import Collector
from betdash.normalize import EntityRegistry
from betdash.normalize.models import RawOdd

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def _raw_odd() -> RawOdd:
    return RawOdd(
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


class FakeAdapter:
    bookmaker = "pari"
    adapter_version = "fake/1"

    def __init__(self, first_success: bool = True):
        self.calls = 0
        self.first_success = first_success
        self.handles_own_retry = False

    def health(self):
        from betdash.db.repository import AdapterHealth

        return AdapterHealth(
            bookmaker=self.bookmaker,
            status="ok",
            last_success=None,
            error_count=0,
            adapter_version=self.adapter_version,
        )

    def fetch_snapshot(self):
        self.calls += 1
        if self.first_success or self.calls >= 3:
            return [_raw_odd()]
        return []


def _collector(adapters, tmp_path):
    return Collector(
        Settings(), Repository(str(tmp_path / "b.sqlite")), adapters, EntityRegistry({})
    )


def test_collector_retries_empty_snapshot(monkeypatch, tmp_path):
    monkeypatch.setattr(ingest.collector, "_sleep", lambda seconds: None, raising=False)
    adapter = FakeAdapter(first_success=False)
    collector = _collector([adapter], tmp_path)
    assert collector.poll_once() == 1
    assert adapter.calls == 3


def test_generic_retry_skips_adapters_with_own_retry(monkeypatch, tmp_path):
    monkeypatch.setattr(ingest.collector, "_sleep", lambda seconds: None, raising=False)
    adapter = FakeAdapter(first_success=False)
    adapter.handles_own_retry = True
    collector = _collector([adapter], tmp_path)
    assert collector.poll_once() == 0
    assert adapter.calls == 1
