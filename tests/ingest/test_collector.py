from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timezone

from betdash.config import Settings
from betdash.db.repository import AdapterHealth, Repository, Snapshot
from betdash.ingest.collector import Collector
from betdash.normalize import EntityRegistry

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


class FakeEmptyAdapter:
    bookmaker = "pari"
    adapter_version = "fake/1"

    def fetch_snapshot(self):
        return []

    def health(self):
        return AdapterHealth(
            bookmaker="pari",
            status="degraded",
            last_success=None,
            error_count=1,
            adapter_version="fake/1",
        )


def seed_snapshot(repo: Repository) -> None:
    repo.save_snapshots(
        [
            Snapshot(
                event_uid="e1",
                bookmaker="pari",
                market="match_winner",
                outcome="p1",
                odds_decimal=2.0,
                observed_at=NOW,
                source_event_id="p1",
                adapter_version="1",
                is_live=False,
            )
        ]
    )


def test_empty_adapter_marks_degraded_and_keeps_last_snapshot(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    seed_snapshot(repo)
    registry = EntityRegistry({})
    collector = Collector(Settings(), repo, [FakeEmptyAdapter()], registry)
    assert collector.poll_once() == 0
    health = {h.bookmaker: h for h in collector.health()}
    assert health["pari"].status == "degraded"
    assert health["pari"].last_error == "empty_snapshot"
    # No-data polls should not inflate failure counters.
    assert health["pari"].error_count == 0
    assert len(repo.last_snapshots("e1")) == 1


class FakeAdapter:
    def __init__(self, bookmaker="pari", rows=None, raises=False, health_status="ok"):
        self.bookmaker = bookmaker
        self.adapter_version = "fake/1"
        self.rows = rows or []
        self.raises = raises
        self.health_status = health_status
        self.calls = 0

    def fetch_snapshot(self):
        self.calls += 1
        if self.raises:
            raise RuntimeError("boom")
        return list(self.rows)

    def health(self):
        return AdapterHealth(
            bookmaker=self.bookmaker,
            status=self.health_status,
            last_success=None,
            error_count=0,
            adapter_version=self.adapter_version,
        )


def make_raw(**overrides):
    from betdash.normalize.models import RawOdd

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


def test_poll_once_skips_live_rows_and_preserves_last_good(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    seed_snapshot(repo)
    registry = EntityRegistry({"Djokovic N.": "djokovic", "Sinner J.": "sinner"})
    adapter = FakeAdapter(rows=[make_raw(is_live=True)])
    collector = Collector(Settings(), repo, [adapter], registry)
    assert collector.poll_once() == 0
    assert len(repo.last_snapshots("e1")) == 1


def test_poll_once_persists_deterministic_name_mapping(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    registry = EntityRegistry({})
    adapter = FakeAdapter(rows=[make_raw()])
    collector = Collector(Settings(), repo, [adapter], registry)
    assert collector.poll_once() == 1
    health = {h.bookmaker: h for h in collector.health()}
    assert health["pari"].status == "ok"
    events = repo.events_for_resolution()
    assert len(events) == 1
    snaps = repo.last_snapshots(events[0].event_uid)
    assert len(snaps) == 1
    assert snaps[0].bookmaker == "pari"


def test_poll_once_isolates_adapter_exception(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    registry = EntityRegistry({"Djokovic N.": "djokovic", "Sinner J.": "sinner"})
    bad = FakeAdapter(bookmaker="pari", raises=True)
    good_rows = [make_raw(bookmaker="fonbet", source_event_id="e2")]
    good = FakeAdapter(bookmaker="fonbet", rows=good_rows)
    collector = Collector(Settings(), repo, [bad, good], registry)
    saved = collector.poll_once()
    assert saved == 1
    health = {h.bookmaker: h for h in collector.health()}
    assert health["pari"].status == "degraded"
    assert health["fonbet"].status == "ok"


def test_poll_once_saves_normalized_snapshot_and_marks_ok(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    registry = EntityRegistry({"Djokovic N.": "djokovic", "Sinner J.": "sinner"})
    rows = [make_raw()]
    collector = Collector(Settings(), repo, [FakeAdapter(rows=rows)], registry)
    saved = collector.poll_once()
    assert saved == 1
    stored = repo.last_snapshots(saved_event_uid(rows[0], registry))
    assert len(stored) == 1
    assert stored[0].bookmaker == "pari"
    assert stored[0].market == "match_winner"
    assert stored[0].outcome == "p1"
    health = {h.bookmaker: h for h in collector.health()}
    assert health["pari"].status == "ok"
    assert health["pari"].error_count == 0
    assert health["pari"].last_success is not None


def saved_event_uid(raw, registry):
    from betdash.normalize import normalize_event

    return normalize_event(raw, registry).event_uid


def test_start_and_stop_register_scheduler(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    registry = EntityRegistry({})
    collector = Collector(Settings(poll_seconds=90), repo, [], registry)
    collector.start()
    try:
        assert collector._scheduler is not None
        jobs = collector._scheduler.get_jobs()
        assert len(jobs) == 1
        assert jobs[0].trigger.interval.total_seconds() == 90
    finally:
        collector.stop()
    assert collector._scheduler is None


def test_degraded_error_count_persists_across_collector_restart(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    registry = EntityRegistry({"Djokovic N.": "djokovic", "Sinner J.": "sinner"})
    last_success = datetime(2026, 3, 1, 11, 0, tzinfo=timezone.utc)
    repo.upsert_adapter_health(
        AdapterHealth(
            bookmaker="pari",
            status="degraded",
            last_success=last_success,
            error_count=3,
            adapter_version="fake/1",
        )
    )

    collector = Collector(Settings(), repo, [FakeAdapter(bookmaker="pari", raises=True)], registry)
    assert collector.poll_once() == 0

    health = {h.bookmaker: h for h in repo.adapter_health()}
    assert health["pari"].status == "degraded"
    assert health["pari"].error_count == 4
    assert health["pari"].last_success == last_success


class _SleepingAdapter:
    def __init__(self, bookmaker, delay, rows, raises=False):
        self.bookmaker = bookmaker
        self.adapter_version = "fake/1"
        self.delay = delay
        self.rows = rows
        self.raises = raises

    def fetch_snapshot(self):
        time.sleep(self.delay)
        if self.raises:
            raise RuntimeError("boom")
        return self.rows

    def health(self):
        return AdapterHealth(
            bookmaker=self.bookmaker,
            status="ok",
            last_success=None,
            error_count=0,
            adapter_version=self.adapter_version,
        )


def test_parallel_fetch_preserves_adapter_order(tmp_path):
    repo = Repository(str(tmp_path / "parallel.sqlite"))
    adapters = [
        _SleepingAdapter("slow", 0.15, ["slow"]),
        _SleepingAdapter("fast", 0.01, ["fast"]),
    ]
    collector = Collector(Settings(), repo, adapters, EntityRegistry({}))

    started = time.monotonic()
    fetched = collector._fetch_all_adapters()
    elapsed = time.monotonic() - started

    assert [row[1] for row in fetched] == ["slow", "fast"]
    assert [row[2] for row in fetched] == [["slow"], ["fast"]]
    assert elapsed < 0.25


def test_parallel_fetch_isolates_adapter_exception(tmp_path):
    repo = Repository(str(tmp_path / "parallel-error.sqlite"))
    adapters = [
        _SleepingAdapter("bad", 0.01, [], raises=True),
        _SleepingAdapter("good", 0.01, ["good"]),
    ]
    collector = Collector(Settings(), repo, adapters, EntityRegistry({}))

    fetched = collector._fetch_all_adapters()

    assert fetched[0][1] == "bad"
    assert fetched[0][2] is None
    assert "RuntimeError: boom" in fetched[0][3]
    assert fetched[1][2] == ["good"]
    assert fetched[1][3] is None


class _BlockingAdapter:
    bookmaker = "slow"
    adapter_version = "fake/1"

    def __init__(self):
        self.calls = 0
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def fetch_snapshot(self):
        self.calls += 1
        self.started.set()
        self.release.wait(timeout=5)
        self.finished.set()
        return ["row"]

    def health(self):
        return AdapterHealth(
            bookmaker=self.bookmaker,
            status="ok",
            last_success=None,
            error_count=0,
            adapter_version=self.adapter_version,
        )


def test_abandoned_fetch_does_not_overlap_next_poll(tmp_path):
    repo = Repository(str(tmp_path / "slow.sqlite"))
    adapter = _BlockingAdapter()
    collector = Collector(Settings(), repo, [adapter], EntityRegistry({}))

    first = collector._fetch_all_adapters(timeout=0.05)

    assert first[0][3] == "fetch_timeout"
    assert adapter.started.wait(timeout=1)
    second = collector._fetch_all_adapters(timeout=0.05)
    assert second[0][3] == "fetch_in_progress"
    assert adapter.calls == 1

    adapter.release.set()
    assert adapter.finished.wait(timeout=1)
    third = collector._fetch_all_adapters(timeout=1)
    assert third[0][2] == ["row"]
    assert adapter.calls == 2


class _UnwritableHealthRepository(Repository):
    def upsert_adapter_health(self, health):
        raise sqlite3.OperationalError("database is locked")


class RecordingRepository(Repository):
    def __init__(self, path):
        super().__init__(str(path))
        self.snapshot_calls = []
        self.event_upserts = []
        self.ingest_batches = []
        self.ingest_kwargs = []

    def save_snapshots(self, snapshots):
        self.snapshot_calls.append(list(snapshots))
        return super().save_snapshots(snapshots)

    def upsert_canonical_event(self, canonical):
        self.event_upserts.append(canonical.event_uid)
        return super().upsert_canonical_event(canonical)

    def save_ingest_batch(self, events, snapshots, **kwargs):
        self.ingest_batches.append((list(events), list(snapshots)))
        self.ingest_kwargs.append(dict(kwargs))
        self.event_upserts.extend(e.event_uid for e in events)
        self.snapshot_calls.append(list(snapshots))
        return super().save_ingest_batch(events, snapshots)


def test_poll_once_batches_writes(tmp_path):
    repo = RecordingRepository(tmp_path / "batched.sqlite")
    registry = EntityRegistry({"Djokovic N.": "djokovic", "Sinner J.": "sinner"})
    rows_a = [make_raw(bookmaker="pari", source_event_id="a")]
    rows_b = [make_raw(bookmaker="fonbet", source_event_id="b", odds_decimal=2.1)]
    adapters = [
        FakeAdapter(bookmaker="pari", rows=rows_a),
        FakeAdapter(bookmaker="fonbet", rows=rows_b),
    ]
    collector = Collector(Settings(), repo, adapters, registry)

    saved = collector.poll_once()

    assert saved == 2
    assert len(repo.snapshot_calls) == 1
    assert len(repo.snapshot_calls[0]) == 2
    assert len(repo.event_upserts) == 1
    assert repo.ingest_kwargs == [{"collapse_repeats": True}]


def test_poll_once_deduplicates_snapshots(tmp_path):
    repo = RecordingRepository(tmp_path / "dedupe.sqlite")
    registry = EntityRegistry({})
    raw = make_raw()
    collector = Collector(Settings(), repo, [FakeAdapter(rows=[raw, raw])], registry)

    collector.poll_once()

    assert len(repo.snapshot_calls) == 1
    assert len(repo.snapshot_calls[0]) == 1


class FailingEventRepository(RecordingRepository):
    def __init__(self, path, failing_uid):
        super().__init__(path)
        self.failing_uid = failing_uid

    def upsert_canonical_event(self, canonical):
        if canonical.event_uid == self.failing_uid:
            raise ValueError("bad canonical")
        return super().upsert_canonical_event(canonical)

    def save_ingest_batch(self, events, snapshots, **kwargs):
        if any(e.event_uid == self.failing_uid for e in events):
            raise ValueError("bad canonical")
        return super().save_ingest_batch(events, snapshots)


def test_payload_hash_is_deterministic():
    rows = [
        make_raw(
            source_event_id="e1", market="match_winner", outcome="p1", line=None, odds_decimal=2.1
        ),
        make_raw(source_event_id="e1", market="total", outcome="over", line=21.5, odds_decimal=1.9),
    ]
    h1 = Collector._payload_hash(rows)
    h2 = Collector._payload_hash(list(rows))
    assert h1 == h2
    assert len(h1) == 64
    assert all(c in "0123456789abcdef" for c in h1)
    assert Collector._payload_hash(list(reversed(rows))) == h1
    mutated = [
        make_raw(
            source_event_id="e1", market="match_winner", outcome="p1", line=None, odds_decimal=2.11
        ),
        rows[1],
    ]
    assert Collector._payload_hash(mutated) != h1

    # Golden literal: canonicalization/sort/field set changes must be deliberate.
    assert h1 == "f004339037fc7977bff0b3acbc0976b1060068c6e835fcf88c49f57b0120dbfd"


def test_poll_once_atomic_batch_failure_marks_ready_adapters_degraded(tmp_path):
    bad_raw = make_raw(bookmaker="pari", participants=("Djokovic N.", "Sinner J."))
    good_raw = make_raw(
        bookmaker="fonbet",
        source_event_id="e2",
        participants=("Medvedev D.", "Rublev A."),
    )
    registry = EntityRegistry(
        {
            "Djokovic N.": "djokovic",
            "Sinner J.": "sinner",
            "Medvedev D.": "medvedev",
            "Rublev A.": "rublev",
        }
    )
    failing_uid = saved_event_uid(bad_raw, registry)
    repo = FailingEventRepository(tmp_path / "canonical-fail.sqlite", failing_uid)
    adapters = [
        FakeAdapter(bookmaker="pari", rows=[bad_raw]),
        FakeAdapter(bookmaker="fonbet", rows=[good_raw]),
    ]
    collector = Collector(Settings(), repo, adapters, registry)

    saved = collector.poll_once()

    assert saved == 0
    assert len(repo.snapshot_calls) == 0
    health = {h.bookmaker: h for h in collector.health()}
    assert health["pari"].status == "degraded"
    assert health["fonbet"].status == "degraded"


def test_collector_persists_parse_telemetry(tmp_path):
    class MixedAdapter:
        bookmaker = "pari"
        adapter_version = "fake/1"

        def fetch_snapshot(self):
            return [
                make_raw(outcome="p1", is_live=True),  # dropped live
                make_raw(outcome="p2", sport="football"),  # dropped non-MVP
                make_raw(outcome="p1"),  # good
            ]

        def health(self):
            return AdapterHealth(
                bookmaker="pari",
                status="ok",
                last_success=None,
                error_count=0,
                adapter_version="fake/1",
            )

    repo = Repository(str(tmp_path / "b.sqlite"))
    registry = EntityRegistry({"Djokovic N.": "djokovic", "Sinner J.": "sinner"})
    collector = Collector(Settings(), repo, [MixedAdapter()], registry)
    saved = collector.poll_once()
    assert saved == 1
    health = {h.bookmaker: h for h in collector.health()}
    h = health["pari"]
    assert h.status == "ok"
    assert h.rows_last_poll == 3
    assert int(h.rows_parsed or 0) == 1
    assert int(h.rows_dropped or 0) == 2
    assert int(h.parse_errors or 0) == 0


def test_collector_reuses_executor_across_polls(tmp_path):
    repo = Repository(str(tmp_path / "reuse.sqlite"))
    adapters = [FakeAdapter(rows=[make_raw()])]
    collector = Collector(Settings(), repo, adapters, EntityRegistry({}))
    try:
        first = collector._fetch_all_adapters()
        first_executor = collector._executor
        assert first_executor is not None
        second = collector._fetch_all_adapters()
        assert collector._executor is first_executor
        assert len(first) == len(second) == 1
    finally:
        collector.stop()


def test_poll_once_never_raises_when_health_persistence_fails(tmp_path):
    repo = _UnwritableHealthRepository(str(tmp_path / "health.sqlite"))
    registry = EntityRegistry({"Djokovic N.": "djokovic", "Sinner J.": "sinner"})
    adapters = [
        FakeAdapter(bookmaker="pari", raises=True),
        FakeAdapter(bookmaker="fonbet", rows=[make_raw(bookmaker="fonbet")]),
    ]
    collector = Collector(Settings(), repo, adapters, registry)

    # The degraded path for pari and the ok path for fonbet both fail to
    # persist health, but the poll result must survive.
    assert collector.poll_once() == 1
