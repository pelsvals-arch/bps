from __future__ import annotations

import os
import signal
import threading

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


def test_start_registers_backfill_job_once():
    scheduler = FakeScheduler()
    worker = worker_module.Worker(Settings(), object(), FakeCollector(), FakeTrainer(), scheduler)

    worker.start()
    worker.start()

    assert [c for c in scheduler.calls if c[0] == "job"] == [("job", "interval", 450)]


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
