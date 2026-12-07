from __future__ import annotations

import logging
import os
import signal
import threading
import time

import pytest
from apscheduler.schedulers.background import BackgroundScheduler

from betdash.app import worker as worker_module
from betdash.config import Settings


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

    def add_job(self, func, trigger, **kwargs):
        self.calls.append(("job", trigger, kwargs.get("seconds")))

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
    assert ("job", "interval", 450) in scheduler.calls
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
    assert jobs == [("job", "interval", 450), ("job", "interval", 300), ("job", "interval", 86400)]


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

    try:
        worker.run()
    except RuntimeError:
        pass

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


def test_memory_logging_is_rate_limited(monkeypatch, caplog):
    monkeypatch.setattr(worker_module, "_last_rss_log_at", None)
    monkeypatch.setattr(worker_module, "_memory_usage_kb", lambda: (1024 * 1024, 2 * 1024 * 1024))

    with caplog.at_level(logging.INFO, logger="betdash.app.worker"):
        worker_module._log_memory_usage()
        worker_module._log_memory_usage()

    messages = [r.message for r in caplog.records if "memory" in r.message]
    assert messages == ["worker: memory rss_mb=1024.0 hwm_mb=2048.0"]
