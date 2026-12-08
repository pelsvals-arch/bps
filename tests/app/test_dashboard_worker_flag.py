from __future__ import annotations

from betdash.app.dashboard import StreamlitRuntime
from betdash.app.worker import acquire_worker_lock, release_worker_lock, worker_lock_path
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


def _settings(tmp_path, **kwargs):
    return Settings(
        db_path=str(tmp_path / "d.sqlite"),
        checkpoint_dir=str(tmp_path / "ck"),
        **kwargs,
    )


def _runtime(settings, collector, trainer):
    return StreamlitRuntime(
        settings=settings,
        repository=object(),
        collector=collector,
        trainer=trainer,
        adapters=[object()],
        risk_engine=object(),
    )


def test_dashboard_trainer_runs_in_light_mode(tmp_path):
    runtime = StreamlitRuntime(
        settings=_settings(tmp_path),
        repository=object(),
        collector=object(),
        trainer=None,
        adapters=[object()],
        risk_engine=object(),
    )
    assert runtime.trainer._heavy_work is False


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


def test_start_workers_skips_when_worker_lock_held(tmp_path):
    settings = _settings(tmp_path)
    lock_path = worker_lock_path(settings.db_path)
    collector = FakeCollector()
    trainer = FakeTrainer()
    runtime = _runtime(settings, collector, trainer)

    assert acquire_worker_lock(lock_path)
    try:
        runtime.start_workers()
        assert not collector.started
        assert not trainer.started
        assert not runtime.started
    finally:
        release_worker_lock(lock_path)

    runtime.start_workers()
    assert collector.started
    assert trainer.started
    runtime.stop_workers()
    assert not lock_path.exists()


def test_stop_workers_releases_shared_worker_lock(tmp_path):
    settings = _settings(tmp_path)
    lock_path = worker_lock_path(settings.db_path)
    runtime = _runtime(settings, FakeCollector(), FakeTrainer())

    runtime.start_workers()
    assert lock_path.exists()

    runtime.stop_workers()
    assert not lock_path.exists()
