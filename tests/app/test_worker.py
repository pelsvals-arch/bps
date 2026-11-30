from __future__ import annotations

import threading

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
    worker = worker_module.Worker(
        Settings(), object(), collector, trainer, scheduler
    )
    worker.start()
    worker.stop()
    assert collector.calls == ["start", "stop"]
    assert trainer.calls == ["start", "stop"]
    assert ("start",) in scheduler.calls
    assert ("job", "interval", 450) in scheduler.calls
    assert scheduler.calls[-1] == ("shutdown", False)


def test_run_worker_returns_after_stop_event(monkeypatch):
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

    worker_module.run_worker(Settings(poll_seconds=60), stop_event=event)

    assert collector.calls == ["start", "stop"]
    assert trainer.calls == ["start", "stop"]
    assert scheduler.calls[-1] == ("shutdown", False)
