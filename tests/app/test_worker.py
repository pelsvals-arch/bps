from __future__ import annotations

import contextlib
import logging
import os
import signal
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from apscheduler.schedulers.background import BackgroundScheduler

from betdash.app import worker as worker_module
from betdash.config import Settings
from betdash.db.repository import Repository


class FakeCollector:
    def __init__(self, *args, **kwargs):
        self.calls: list[str] = []

    def start(self):
        self.calls.append("start")

    def stop(self):
        self.calls.append("stop")


class FakeTrainer:
    def __init__(self, *args, **kwargs):
        self.calls: list[str] = []

    def start(self):
        self.calls.append("start")

    def stop(self):
        self.calls.append("stop")


class FakeScheduler:
    def __init__(self, *args, **kwargs):
        self.calls: list[tuple] = []
        self.jobs: list[tuple] = []

    def add_job(self, func, trigger, **kwargs):
        self.calls.append(("job", trigger, kwargs.get("seconds")))
        self.jobs.append((func, trigger, kwargs))

    def start(self):
        self.calls.append(("start",))

    def shutdown(self, wait=False):
        self.calls.append(("shutdown", wait))


def test_worker_starts_and_stops_owned_components():
    collector = FakeCollector()
    trainer = FakeTrainer()
    scheduler = FakeScheduler()
    worker = worker_module.Worker(Settings(), object(), collector, trainer, scheduler)
    worker.start()
    worker.stop()
    assert collector.calls == ["start", "stop"]
    assert trainer.calls == ["start", "stop"]
    assert ("start",) in scheduler.calls
    assert scheduler.calls.count(("job", "cron", None)) >= 3
    assert scheduler.calls[-1] == ("shutdown", False)


def test_run_worker_returns_after_stop_event(tmp_path, monkeypatch):
    event = threading.Event()
    event.set()
    collector = FakeCollector()
    trainer = FakeTrainer()
    scheduler = FakeScheduler()
    monkeypatch.setattr(worker_module, "Repository", lambda *a, **k: object())
    monkeypatch.setattr(worker_module, "default_adapters", lambda settings: [])
    monkeypatch.setattr(worker_module, "EntityRegistry", lambda mapping: object())
    monkeypatch.setattr(worker_module, "Collector", lambda *a, **k: collector)
    monkeypatch.setattr(worker_module, "Trainer", lambda *a, **k: trainer)
    monkeypatch.setattr(worker_module, "BackgroundScheduler", lambda *a, **k: scheduler)

    worker_module.run_worker(
        Settings(poll_seconds=60, db_path=str(tmp_path / "test.db")), stop_event=event
    )

    assert collector.calls == ["start", "stop"]
    assert trainer.calls == ["start", "stop"]
    assert scheduler.calls[-1] == ("shutdown", False)


def test_start_registers_jobs_once():
    scheduler = FakeScheduler()
    worker = worker_module.Worker(Settings(), object(), FakeCollector(), FakeTrainer(), scheduler)

    worker.start()
    worker.start()

    jobs = [c for c in scheduler.calls if c[0] == "job"]
    assert len(jobs) == 8
    assert jobs.count(("job", "interval", 300)) == 1
    assert jobs.count(("job", "interval", 43200)) == 1
    assert jobs.count(("job", "interval", 3600)) == 0
    assert jobs.count(("job", "cron", None)) == 6

    cron = [kwargs for _func, trigger, kwargs in scheduler.jobs if trigger == "cron"]
    # The hourly SQLite writers each own a distinct minute so they never hold
    # the write lock at the same time as the collector.
    hourly_minutes = {kw.get("minute") for kw in cron if kw.get("hour") is None}
    assert hourly_minutes == {
        worker_module._CLOSING_LINES_MINUTE,
        worker_module._CLV_MINUTE,
        worker_module._OUTCOMES_MINUTE,
        worker_module._WAL_CHECKPOINT_MINUTE,
    }
    assert len(hourly_minutes) == 4
    assert any(kw.get("hour") == 4 and kw.get("minute") == 40 for kw in cron)
    assert any(
        kw.get("day_of_week") == "mon" and kw.get("hour") == 5 and kw.get("minute") == 0
        for kw in cron
    )


def test_prune_snapshots_uses_retention_settings(monkeypatch):
    calls: list[tuple[str, int, bool]] = []

    def fake_prune(db_path, keep_days, vacuum):
        calls.append((db_path, keep_days, vacuum))
        return {"ok": True, "deleted": 0}

    monkeypatch.setattr(worker_module, "prune_old_snapshots", fake_prune)
    settings = Settings(snapshot_keep_days=30)
    worker = worker_module.Worker(
        settings, object(), FakeCollector(), FakeTrainer(), FakeScheduler()
    )

    worker._prune_snapshots()

    assert calls == [(settings.db_path, 30, False)]


def test_prune_snapshots_never_raises(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("db gone")

    monkeypatch.setattr(worker_module, "prune_old_snapshots", boom)
    worker = worker_module.Worker(
        Settings(), object(), FakeCollector(), FakeTrainer(), FakeScheduler()
    )

    worker._prune_snapshots()


def test_stop_is_idempotent_with_unstarted_scheduler():
    worker = worker_module.Worker(
        Settings(), object(), FakeCollector(), FakeTrainer(), BackgroundScheduler()
    )

    worker.stop()
    worker.stop()


def test_stop_sets_stop_event():
    event = threading.Event()
    worker = worker_module.Worker(
        Settings(), object(), FakeCollector(), FakeTrainer(), FakeScheduler(), event
    )

    worker.stop()

    assert event.is_set()


def test_run_stops_components_when_start_fails():
    class FailingCollector(FakeCollector):
        def start(self):
            raise RuntimeError("start failed")

    collector = FailingCollector()
    trainer = FakeTrainer()
    scheduler = FakeScheduler()
    worker = worker_module.Worker(
        Settings(), object(), collector, trainer, scheduler, threading.Event()
    )

    with contextlib.suppress(RuntimeError):
        worker.run()

    assert trainer.calls == ["stop"]
    assert scheduler.calls[-1] == ("shutdown", False)


def test_install_signal_handlers_requests_stop(monkeypatch):
    event = threading.Event()
    handlers = {}
    monkeypatch.setattr(
        worker_module.signal,
        "signal",
        lambda signum, handler: handlers.__setitem__(signum, handler),
    )

    worker_module._install_signal_handlers(event)
    handlers[signal.SIGTERM](signal.SIGTERM, None)

    assert event.is_set()


def test_worker_acquires_and_releases_lock(tmp_path):
    lock_path = tmp_path / "worker.lock"
    worker = worker_module.Worker(
        Settings(), object(), FakeCollector(), FakeTrainer(), FakeScheduler(), None, lock_path
    )

    worker.start()
    assert lock_path.read_text() == str(os.getpid())
    worker.stop()
    assert not lock_path.exists()


def test_worker_rejects_second_live_lock(tmp_path):
    lock_path = tmp_path / "worker.lock"
    first = worker_module.Worker(
        Settings(), object(), FakeCollector(), FakeTrainer(), FakeScheduler(), None, lock_path
    )
    second = worker_module.Worker(
        Settings(), object(), FakeCollector(), FakeTrainer(), FakeScheduler(), None, lock_path
    )
    first.start()
    try:
        with pytest.raises(RuntimeError, match="already running"):
            second.start()
    finally:
        first.stop()


def test_worker_lock_path_is_next_to_database(tmp_path):
    assert (
        worker_module.worker_lock_path(tmp_path / "betdash.sqlite")
        == tmp_path / "betdash.sqlite.worker.lock"
    )


def test_stop_is_bounded_when_trainer_stop_hangs():
    release = threading.Event()
    scheduler = FakeScheduler()

    class BlockingTrainer(FakeTrainer):
        def stop(self):
            release.wait(2)

    worker = worker_module.Worker(
        Settings(),
        object(),
        FakeCollector(),
        BlockingTrainer(),
        scheduler,
        stop_timeout=0.05,
    )

    started = time.monotonic()
    try:
        worker.stop()
    finally:
        release.set()

    assert time.monotonic() - started < 1.0
    assert ("shutdown", False) in scheduler.calls


def test_memory_usage_reads_proc_status(monkeypatch):
    class FakeStatus:
        def __enter__(self):
            return iter(["Name:\tpython\n", "VmRSS:\t  1024 kB\n", "VmHWM:\t  2048 kB\n"])

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(worker_module, "open", lambda *a, **k: FakeStatus(), raising=False)

    assert worker_module._memory_usage_kb() == (1024, 2048)


def test_memory_usage_falls_back_to_getrusage(monkeypatch):
    def no_proc(*args, **kwargs):
        raise OSError("no /proc")

    monkeypatch.setattr(worker_module, "open", no_proc, raising=False)
    monkeypatch.setattr(worker_module.sys, "platform", "linux")
    monkeypatch.setattr(
        "resource.getrusage",
        lambda who: type("Usage", (), {"ru_maxrss": 4096})(),
    )

    assert worker_module._memory_usage_kb() == (None, 4096)


def test_memory_usage_converts_bytes_on_macos(monkeypatch):
    def no_proc(*args, **kwargs):
        raise OSError("no /proc")

    monkeypatch.setattr(worker_module, "open", no_proc, raising=False)
    monkeypatch.setattr(worker_module.sys, "platform", "darwin")
    monkeypatch.setattr(
        "resource.getrusage",
        lambda who: type("Usage", (), {"ru_maxrss": 2048})(),
    )

    assert worker_module._memory_usage_kb() == (None, 2)


def test_memory_usage_returns_unknown_when_getrusage_fails(monkeypatch, caplog):
    def no_proc(*args, **kwargs):
        raise OSError("no /proc")

    def broken(*args, **kwargs):
        raise RuntimeError("resource unavailable")

    monkeypatch.setattr(worker_module, "open", no_proc, raising=False)
    monkeypatch.setattr("resource.getrusage", broken)

    with caplog.at_level(logging.DEBUG, logger="betdash.app.worker"):
        assert worker_module._memory_usage_kb() == (None, None)

    assert "failed to read process memory usage" in caplog.text


def test_memory_logging_is_rate_limited(monkeypatch, caplog):
    monkeypatch.setattr(worker_module, "_last_rss_log_at", None)
    monkeypatch.setattr(worker_module, "_memory_usage_kb", lambda: (1024 * 1024, 2 * 1024 * 1024))

    with caplog.at_level(logging.INFO, logger="betdash.app.worker"):
        worker_module._log_memory_usage()
        worker_module._log_memory_usage()

    messages = [r.message for r in caplog.records if "memory" in r.message]
    assert messages == ["worker: memory rss_mb=1024.0 hwm_mb=2048.0"]


def test_hourly_jobs_refresh_closing_lines_and_clv(monkeypatch):
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(
        worker_module,
        "refresh_closing_lines",
        lambda repo: calls.append(("closing", repo)) or 3,
    )
    monkeypatch.setattr(
        worker_module, "backfill_clv", lambda repo: calls.append(("clv", repo)) or 2
    )
    repository = object()
    worker = worker_module.Worker(
        Settings(), repository, FakeCollector(), FakeTrainer(), FakeScheduler()
    )

    worker._refresh_closing_lines()
    worker._backfill_clv()

    assert calls == [("closing", repository), ("clv", repository)]


def test_hourly_jobs_never_raise(monkeypatch):
    def boom(repo):
        raise RuntimeError("db gone")

    monkeypatch.setattr(worker_module, "refresh_closing_lines", boom)
    monkeypatch.setattr(worker_module, "backfill_clv", boom)
    worker = worker_module.Worker(
        Settings(), object(), FakeCollector(), FakeTrainer(), FakeScheduler()
    )

    worker._refresh_closing_lines()
    worker._backfill_clv()


def test_maintenance_applies_canonical_dedup(monkeypatch):
    dedup_calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        worker_module,
        "compact_snapshots",
        lambda *a, **k: {"ok": True, "deleted": 0, "candidates": 0},
    )
    monkeypatch.setattr(
        worker_module, "prune_prediction_artifacts", lambda *a, **k: {"ok": True, "deleted": {}}
    )
    monkeypatch.setattr(
        worker_module,
        "prune_old_snapshots",
        lambda *a, **k: {"ok": True, "deleted": 0, "vacuumed": True},
    )
    monkeypatch.setattr(
        worker_module,
        "dedup_canonical_events",
        lambda db_path, dry_run=False: (
            dedup_calls.append((db_path, dry_run)) or {"ok": True, "merged_losers": 2}
        ),
    )
    settings = Settings(dedup_auto_apply=True)
    worker = worker_module.Worker(
        settings, object(), FakeCollector(), FakeTrainer(), FakeScheduler()
    )

    worker._run_maintenance()

    assert dedup_calls == [(settings.db_path, False)]


def test_maintenance_skips_canonical_dedup_when_disabled(monkeypatch):
    dedup_calls: list[bool] = []
    monkeypatch.setattr(
        worker_module,
        "compact_snapshots",
        lambda *a, **k: {"ok": True, "deleted": 0, "candidates": 0},
    )
    monkeypatch.setattr(
        worker_module, "prune_prediction_artifacts", lambda *a, **k: {"ok": True, "deleted": {}}
    )
    monkeypatch.setattr(
        worker_module,
        "prune_old_snapshots",
        lambda *a, **k: {"ok": True, "deleted": 0, "vacuumed": True},
    )
    monkeypatch.setattr(
        worker_module, "dedup_canonical_events", lambda *a, **k: dedup_calls.append(True)
    )
    settings = Settings(dedup_auto_apply=False)
    worker = worker_module.Worker(
        settings, object(), FakeCollector(), FakeTrainer(), FakeScheduler()
    )

    worker._run_maintenance()

    assert dedup_calls == []


def test_weekly_maintenance_vacuums_with_retention_settings(monkeypatch):
    calls: list[tuple[str, int, bool]] = []
    artifact_calls: list[tuple[str, int, bool, bool]] = []

    def fake_prune(db_path, keep_days, vacuum):
        calls.append((db_path, keep_days, vacuum))
        return {"ok": True, "deleted": 0, "vacuumed": True}

    def fake_artifacts(db_path, keep_days, dry_run=False, vacuum=False):
        artifact_calls.append((db_path, keep_days, dry_run, vacuum))
        return {"ok": True, "deleted": {}}

    monkeypatch.setattr(worker_module, "prune_old_snapshots", fake_prune)
    monkeypatch.setattr(worker_module, "prune_prediction_artifacts", fake_artifacts)
    monkeypatch.setattr(
        worker_module,
        "compact_snapshots",
        lambda *a, **k: {"ok": True, "deleted": 0, "candidates": 0},
    )
    monkeypatch.setattr(
        worker_module,
        "dedup_canonical_events",
        lambda *a, **k: {"ok": True, "merged_losers": 0},
    )
    settings = Settings(snapshot_keep_days=30, prediction_artifact_keep_days=90)
    worker = worker_module.Worker(
        settings, object(), FakeCollector(), FakeTrainer(), FakeScheduler()
    )

    worker._run_maintenance()

    assert calls == [(settings.db_path, 30, True)]
    assert artifact_calls == [(settings.db_path, 90, False, False)]


def test_weekly_maintenance_skips_busy_database_without_raising(monkeypatch):
    monkeypatch.setattr(
        worker_module,
        "prune_old_snapshots",
        lambda *args, **kwargs: {"ok": False, "error": "database_locked"},
    )
    monkeypatch.setattr(
        worker_module, "prune_prediction_artifacts", lambda *a, **k: {"ok": True, "deleted": {}}
    )
    monkeypatch.setattr(
        worker_module,
        "compact_snapshots",
        lambda *a, **k: {"ok": True, "deleted": 0, "candidates": 0},
    )
    monkeypatch.setattr(
        worker_module,
        "dedup_canonical_events",
        lambda *a, **k: {"ok": True, "merged_losers": 0},
    )
    worker = worker_module.Worker(
        Settings(), object(), FakeCollector(), FakeTrainer(), FakeScheduler()
    )

    worker._run_maintenance()


def test_weekly_maintenance_vacuums_even_without_deletions(monkeypatch):
    monkeypatch.setattr(
        worker_module,
        "prune_old_snapshots",
        lambda *args, **kwargs: {"ok": True, "deleted": 0, "vacuumed": False},
    )
    monkeypatch.setattr(
        worker_module, "prune_prediction_artifacts", lambda *a, **k: {"ok": True, "deleted": {}}
    )
    monkeypatch.setattr(
        worker_module,
        "compact_snapshots",
        lambda *a, **k: {"ok": True, "deleted": 0, "candidates": 0},
    )
    monkeypatch.setattr(
        worker_module,
        "dedup_canonical_events",
        lambda *a, **k: {"ok": True, "merged_losers": 0},
    )
    calls: list[bool] = []
    monkeypatch.setattr(
        worker_module.Worker,
        "_vacuum_if_idle",
        lambda self: calls.append(True) or True,
    )
    worker = worker_module.Worker(
        Settings(), object(), FakeCollector(), FakeTrainer(), FakeScheduler()
    )

    worker._run_maintenance()

    assert calls == [True]


class _Cursor:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


def test_vacuum_if_idle_skips_while_checkpoint_is_busy(tmp_path, monkeypatch):
    db = tmp_path / "b.sqlite"
    db.touch()
    executed: list[str] = []

    class BusyConnection:
        def execute(self, sql, params=()):
            executed.append(sql)
            if sql.startswith("PRAGMA busy_timeout") or sql.startswith("PRAGMA foreign_keys"):
                return _Cursor(None)
            if sql.startswith("PRAGMA wal_checkpoint"):
                return _Cursor((1, 0, 0))
            raise AssertionError("VACUUM must not run while the DB is busy")

        def commit(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(worker_module.sqlite3, "connect", lambda *a, **k: BusyConnection())
    worker = worker_module.Worker(
        Settings(db_path=str(db)), object(), FakeCollector(), FakeTrainer(), FakeScheduler()
    )

    assert worker._vacuum_if_idle() is False
    assert not any(sql == "VACUUM" for sql in executed)


def test_vacuum_if_idle_runs_vacuum_when_idle(tmp_path, monkeypatch):
    db = tmp_path / "b.sqlite"
    db.touch()
    executed: list[str] = []

    class IdleConnection:
        def execute(self, sql, params=()):
            executed.append(sql)
            if sql.startswith("PRAGMA busy_timeout") or sql.startswith("PRAGMA foreign_keys"):
                return _Cursor(None)
            return _Cursor((0, 0, 0))

        def commit(self):
            executed.append("commit")

        def close(self):
            pass

    monkeypatch.setattr(worker_module.sqlite3, "connect", lambda *a, **k: IdleConnection())
    worker = worker_module.Worker(
        Settings(db_path=str(db)), object(), FakeCollector(), FakeTrainer(), FakeScheduler()
    )

    assert worker._vacuum_if_idle() is True
    assert "VACUUM" in executed


def test_vacuum_if_idle_swallows_locked_errors(tmp_path, monkeypatch):
    db = tmp_path / "b.sqlite"
    db.touch()

    class LockedConnection:
        def execute(self, sql, params=()):
            raise worker_module.sqlite3.OperationalError("database is locked")

        def close(self):
            pass

    monkeypatch.setattr(worker_module.sqlite3, "connect", lambda *a, **k: LockedConnection())
    worker = worker_module.Worker(
        Settings(db_path=str(db)), object(), FakeCollector(), FakeTrainer(), FakeScheduler()
    )

    assert worker._vacuum_if_idle() is False


def _seed_outcomes(repo, rows):
    with repo.connection() as conn:
        for prediction_id, model_prob, actual, settled_at in rows:
            conn.execute(
                """
                INSERT INTO prediction_outcomes(
                    prediction_id, event_uid, market, outcome, model_prob,
                    actual, brier, log_loss, settled_at
                ) VALUES (?, 'e1', 'match_winner', 'p1', ?, ?, 0.0, 0.0, ?)
                """,
                (prediction_id, model_prob, actual, settled_at),
            )


def _seed_model_run(repo, metrics_json: str, created_at: str) -> None:
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO model_runs(run_id, features_version, created_at, metrics_json) "
            "VALUES ('run-1', 'v1', ?, ?)",
            (created_at, metrics_json),
        )


def test_calibration_drift_compares_recent_ece_with_stored_model_ece(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime.now(UTC)
    _seed_model_run(repo, '{"ece": 0.02}', now.isoformat())
    _seed_outcomes(
        repo,
        [
            ("p1", 0.9, 0, (now - timedelta(days=1)).isoformat()),
            ("p2", 0.9, 0, (now - timedelta(days=2)).isoformat()),
        ],
    )

    report = worker_module.calibration_drift_report(repo)

    assert report["baseline_source"] == "model_runs.ece"
    assert report["baseline_ece"] == pytest.approx(0.02)
    assert report["recent_ece"] == pytest.approx(0.9)
    assert report["delta"] == pytest.approx(0.88)
    assert report["drifted"] is True


def test_calibration_drift_falls_back_to_older_outcomes(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime.now(UTC)
    _seed_outcomes(
        repo,
        [
            ("old-1", 0.95, 0, (now - timedelta(days=90)).isoformat()),
            ("old-2", 0.95, 0, (now - timedelta(days=91)).isoformat()),
            ("new-1", 0.95, 0, (now - timedelta(days=1)).isoformat()),
        ],
    )

    report = worker_module.calibration_drift_report(repo)

    assert report["baseline_source"] == "older_outcomes"
    assert report["baseline_ece"] == pytest.approx(0.95)
    assert report["recent_ece"] == pytest.approx(0.95)
    assert report["drifted"] is False


def test_calibration_drift_without_baseline_does_not_alert(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime.now(UTC)
    _seed_outcomes(repo, [("p1", 0.5, 1, (now - timedelta(days=1)).isoformat())])

    report = worker_module.calibration_drift_report(repo)

    assert report["baseline_source"] is None
    assert report["drifted"] is False


def test_calibration_drift_job_emits_alert_only_when_drifted(monkeypatch):
    alerts: list[tuple] = []
    monkeypatch.setattr(
        worker_module,
        "emit_alert",
        lambda settings, kind, message, **fields: alerts.append((kind, message, fields)),
    )
    worker = worker_module.Worker(
        Settings(), object(), FakeCollector(), FakeTrainer(), FakeScheduler()
    )
    monkeypatch.setattr(
        worker_module,
        "calibration_drift_report",
        lambda repo: {"drifted": False, "recent_ece": 0.1, "baseline_ece": 0.1},
    )
    worker._check_calibration_drift()
    assert alerts == []

    monkeypatch.setattr(
        worker_module,
        "calibration_drift_report",
        lambda repo: {
            "drifted": True,
            "recent_ece": 0.2,
            "baseline_ece": 0.1,
            "delta": 0.1,
            "threshold": 0.05,
        },
    )
    worker._check_calibration_drift()

    assert len(alerts) == 1
    kind, message, fields = alerts[0]
    assert kind == "calibration_drift"
    assert "0.100" in message
    assert fields["delta"] == pytest.approx(0.1)
