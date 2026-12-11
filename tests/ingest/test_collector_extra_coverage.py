"""Extra collector coverage: failure isolation, legacy health interfaces, drops."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from betdash.config import Settings
from betdash.db.repository import AdapterHealth, Repository
from betdash.ingest.collector import Collector
from betdash.normalize import EntityRegistry
from betdash.normalize.models import RawOdd

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def _settings(tmp_path) -> Settings:
    return Settings(db_path=str(tmp_path / "settings.sqlite"))


def make_raw(**overrides) -> RawOdd:
    values = dict(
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
    values.update(overrides)
    return RawOdd(**values)


class FakeAdapter:
    def __init__(self, bookmaker="pari", rows=None, raises=False):
        self.bookmaker = bookmaker
        self.adapter_version = "fake/1"
        self.rows = rows or []
        self.raises = raises
        self.handles_own_retry = True

    def fetch_snapshot(self):
        if self.raises:
            raise RuntimeError("boom")
        return list(self.rows)

    def health(self):
        return AdapterHealth(
            bookmaker=self.bookmaker,
            status="ok",
            last_success=None,
            error_count=0,
            adapter_version=self.adapter_version,
        )


def test_poll_once_survives_fetch_orchestration_failure(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    collector = Collector(_settings(tmp_path), repo, [], EntityRegistry({}))

    def explode(timeout=120.0):
        raise RuntimeError("orchestration exploded")

    collector._fetch_all_adapters = explode

    assert collector.poll_once() == 0


class BrokenHealthRepository(Repository):
    def list_adapter_health(self):
        raise sqlite3.OperationalError("health table unavailable")


def test_collector_survives_unreadable_health_repository(tmp_path):
    repo = BrokenHealthRepository(str(tmp_path / "b.sqlite"))
    collector = Collector(_settings(tmp_path), repo, [FakeAdapter(rows=[])], EntityRegistry({}))

    assert collector.poll_once() == 0
    assert collector._error_counts["pari"] == 0
    assert collector._adapter_versions["pari"] == "fake/1"


def test_ensure_bookmaker_state_loads_matching_health_row(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    repo.upsert_adapter_health(AdapterHealth("fonbet", "ok", NOW, 0, "v1"))
    repo.upsert_adapter_health(
        AdapterHealth(
            "pari",
            "degraded",
            NOW,
            4,
            "v9",
            rows_parsed=7,
            rows_dropped=2,
            parse_errors=1,
        )
    )
    collector = Collector(_settings(tmp_path), repo, [], EntityRegistry({}))
    collector._error_counts.pop("pari")

    collector._ensure_bookmaker_state(FakeAdapter(), "pari")

    assert collector._error_counts["pari"] == 4
    assert collector._rows_parsed["pari"] == 7
    assert collector._rows_dropped["pari"] == 2
    assert collector._parse_errors["pari"] == 1


class BrokenVersionAdapter:
    bookmaker = "weird"

    def health(self):
        raise RuntimeError("no health")

    @property
    def adapter_version(self):
        raise RuntimeError("no version")


def test_ensure_bookmaker_state_defaults_version_when_metadata_fails(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    collector = Collector(_settings(tmp_path), repo, [], EntityRegistry({}))

    collector._ensure_bookmaker_state(BrokenVersionAdapter(), "weird")

    assert collector._adapter_versions["weird"] == "unknown"
    assert collector._error_counts["weird"] == 0


def test_fetch_all_adapters_without_adapters_returns_empty(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    collector = Collector(_settings(tmp_path), repo, [], EntityRegistry({}))

    assert collector._fetch_all_adapters() == []


def test_fetch_all_adapters_reports_worker_crash(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))
    adapter = FakeAdapter()
    collector = Collector(_settings(tmp_path), repo, [adapter], EntityRegistry({}))

    def crash(_adapter):
        raise RuntimeError("worker crashed")

    monkeypatch.setattr(collector, "_fetch_with_retry", crash)

    assert collector._fetch_all_adapters() == [
        (adapter, "pari", None, "RuntimeError: worker crashed")
    ]


def test_normalization_drops_noise_and_reports_parse_errors(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    registry = EntityRegistry(
        {
            "Djokovic N.": ["a", "b"],  # ambiguous alias -> zero confidence
            "Sinner J.": "s",
            "Medvedev D.": "m",
        }
    )
    rows = [
        make_raw(market="mystery", participants=("Sinner J.",)),
        make_raw(participants=("Djokovic N.", "Sinner J.")),
        make_raw(market=None),
        make_raw(participants=("Sinner J.", "Medvedev D."), outcome="p2"),
    ]
    collector = Collector(_settings(tmp_path), repo, [FakeAdapter(rows=rows)], registry)

    assert collector.poll_once() == 1
    health = {row.bookmaker: row for row in collector.health()}["pari"]
    assert health.status == "ok"
    assert health.rows_last_poll == 4
    assert int(health.rows_parsed or 0) == 1
    assert int(health.rows_dropped or 0) == 2
    assert int(health.parse_errors or 0) == 1


def test_start_is_idempotent(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    collector = Collector(_settings(tmp_path), repo, [], EntityRegistry({}))
    collector.start()
    try:
        scheduler = collector._scheduler
        collector.start()
        assert collector._scheduler is scheduler
    finally:
        collector.stop()
    assert collector._scheduler is None


class LegacyHealthRepository:
    def __init__(self, rows):
        self._rows = rows

    def adapter_health(self):
        return self._rows


def test_health_falls_back_to_legacy_adapter_health(tmp_path):
    row = AdapterHealth("pari", "ok", NOW, 0, "v1")
    collector = Collector(
        _settings(tmp_path), LegacyHealthRepository([row]), [], EntityRegistry({})
    )

    assert collector.health() == [row]


def test_health_returns_empty_when_legacy_repository_returns_non_list(tmp_path):
    row = AdapterHealth("pari", "ok", NOW, 0, "v1")
    collector = Collector(
        _settings(tmp_path), LegacyHealthRepository((row,)), [], EntityRegistry({})
    )

    assert collector.health() == []


class UnhealthyAdapter:
    bookmaker = "pari"
    adapter_version = "v1"
    handles_own_retry = True

    def fetch_snapshot(self):
        raise RuntimeError("down")

    def health(self):
        raise RuntimeError("health unavailable")


def test_degraded_path_survives_adapter_health_exception(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    collector = Collector(_settings(tmp_path), repo, [UnhealthyAdapter()], EntityRegistry({}))

    assert collector.poll_once() == 0
    health = {row.bookmaker: row for row in repo.list_adapter_health()}["pari"]
    assert health.status == "degraded"
    assert health.last_error == "RuntimeError: down"


def test_naive_last_success_is_treated_as_utc(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    repo.upsert_adapter_health(
        AdapterHealth("pari", "degraded", datetime(2026, 3, 1, 11, 0), 1, "v1")
    )
    collector = Collector(_settings(tmp_path), repo, [FakeAdapter(raises=True)], EntityRegistry({}))

    assert collector.poll_once() == 0
    health = {row.bookmaker: row for row in repo.list_adapter_health()}["pari"]
    assert health.freshness_sec is not None
    assert health.freshness_sec >= 0


class BriefHealthRepository(Repository):
    def __init__(self, path):
        super().__init__(path)
        self.brief = []

    def adapter_health_upsert(self, health):
        self.brief.append(health)


def test_health_upsert_prefers_brief_method_name(tmp_path):
    repo = BriefHealthRepository(str(tmp_path / "b.sqlite"))
    collector = Collector(
        _settings(tmp_path),
        repo,
        [FakeAdapter(rows=[make_raw()])],
        EntityRegistry({"Djokovic N.": "d", "Sinner J.": "s"}),
    )

    assert collector.poll_once() == 1
    assert repo.brief
    assert repo.brief[0].status == "ok"


class LegacyUpsertRepository:
    def __init__(self):
        self.calls = []

    def list_adapter_health(self):
        return []

    def save_ingest_batch(self, events, snapshots, **kwargs):
        return len(snapshots)

    def adapter_health(self, *args):
        self.calls.append(args)
        return None


def test_health_upsert_supports_legacy_positional_signature(tmp_path):
    repo = LegacyUpsertRepository()
    collector = Collector(
        _settings(tmp_path),
        repo,
        [FakeAdapter(rows=[make_raw()])],
        EntityRegistry({"Djokovic N.": "d", "Sinner J.": "s"}),
    )

    assert collector.poll_once() == 1
    assert repo.calls
    assert repo.calls[0][0] == "pari"
    assert repo.calls[0][1] == "ok"


class LegacyTypeErrorRepository:
    upsert_adapter_health = None

    def list_adapter_health(self):
        return []

    def save_ingest_batch(self, events, snapshots, **kwargs):
        return len(snapshots)

    def adapter_health(self, *args):
        raise TypeError("legacy signature rejected")


def test_health_upsert_swallows_legacy_signature_type_error(tmp_path):
    repo = LegacyTypeErrorRepository()
    collector = Collector(
        _settings(tmp_path),
        repo,
        [FakeAdapter(rows=[make_raw()])],
        EntityRegistry({"Djokovic N.": "d", "Sinner J.": "s"}),
    )

    # The health write fails twice (legacy call and final fallback), but the
    # poll result must survive.
    assert collector.poll_once() == 1


class NamelessAdapter:
    adapter_version = "v1"

    def health(self):
        raise RuntimeError("no health")

    def fetch_snapshot(self):
        return []


def test_bookmaker_and_version_fallbacks(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    collector = Collector(_settings(tmp_path), repo, [], EntityRegistry({}))
    adapter = NamelessAdapter()

    assert collector._bookmaker(adapter) == "unknown"
    assert collector._adapter_version(adapter) == "v1"


class CloseFailRepository(Repository):
    def close_markets_for_started_events(self, now=None):
        raise sqlite3.OperationalError("locked")


def test_poll_survives_close_markets_failure(tmp_path):
    repo = CloseFailRepository(str(tmp_path / "b.sqlite"))
    collector = Collector(
        _settings(tmp_path),
        repo,
        [FakeAdapter(rows=[make_raw()])],
        EntityRegistry({"Djokovic N.": "d", "Sinner J.": "s"}),
    )

    assert collector.poll_once() == 1


def test_payload_hash_failure_marks_adapter_degraded(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))
    collector = Collector(
        _settings(tmp_path),
        repo,
        [FakeAdapter(rows=[make_raw()])],
        EntityRegistry({}),
    )

    def bad_hash(_rows):
        raise ValueError("bad payload")

    monkeypatch.setattr(collector, "_payload_hash", bad_hash)

    assert collector.poll_once() == 0
    health = {row.bookmaker: row for row in repo.list_adapter_health()}["pari"]
    assert health.status == "degraded"
    assert health.last_error == "payload_hash_error"
    assert health.parse_errors == 1


def test_normalization_failure_marks_adapter_degraded(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "b.sqlite"))
    collector = Collector(
        _settings(tmp_path),
        repo,
        [FakeAdapter(rows=[make_raw()])],
        EntityRegistry({}),
    )

    def boom(*args, **kwargs):
        raise ValueError("bad normalization")

    monkeypatch.setattr(collector, "_normalize_fetched", boom)

    assert collector.poll_once() == 0
    health = {row.bookmaker: row for row in repo.list_adapter_health()}["pari"]
    assert health.status == "degraded"
    assert health.last_error == "ingest:ValueError"
