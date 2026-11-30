from __future__ import annotations

from betdash.app.dashboard import StreamlitRuntime
from betdash.config import Settings


class FakeCollector:
    def __init__(self):
        self.started = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class FakeTrainer:
    def __init__(self):
        self.started = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


def test_start_workers_skips_when_disabled():
    collector = FakeCollector()
    trainer = FakeTrainer()
    runtime = StreamlitRuntime(
        settings=Settings(dashboard_workers_enabled=False),
        repository=object(),
        collector=collector,
        trainer=trainer,
    )

    runtime.start_workers()

    assert not collector.started
    assert not trainer.started
