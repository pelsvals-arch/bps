"""Long-running worker for collection, training, and outcome backfill."""

from __future__ import annotations

import logging
import os
import signal
import threading
from pathlib import Path
from typing import Any

from apscheduler.schedulers import SchedulerNotRunningError
from apscheduler.schedulers.background import BackgroundScheduler

from betdash.analytics.prediction_outcomes import backfill_prediction_outcomes
from betdash.app.dashboard import default_adapters
from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.ingest.collector import Collector
from betdash.models.trainer import Trainer
from betdash.normalize import EntityRegistry

logger = logging.getLogger(__name__)


def _install_signal_handlers(stop_event: threading.Event) -> None:
    """Turn SIGTERM/SIGINT into a cooperative stop request."""

    def request_stop(signum, frame):  # noqa: ANN001, ARG001
        stop_event.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)


class Worker:
    """Own the periodic collector, trainer, and outcome-backfill jobs."""

    def __init__(
        self,
        settings: Settings,
        repository: Any,
        collector: Any,
        trainer: Any,
        scheduler: Any | None = None,
        stop_event: threading.Event | None = None,
        lock_path: Path | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.collector = collector
        self.trainer = trainer
        self.scheduler = scheduler if scheduler is not None else BackgroundScheduler()
        self.stop_event = stop_event if stop_event is not None else threading.Event()
        self._started = False
        self.lock_path = lock_path
        self._lock_acquired = False

    def _backfill_outcomes(self) -> None:
        try:
            backfill_prediction_outcomes(self.repository)
        except Exception:
            logger.exception("worker: outcome backfill failed")

    def _acquire_lock(self) -> None:
        if self.lock_path is None:
            return
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                pid = int(self.lock_path.read_text().strip())
            except (OSError, ValueError) as exc:
                raise RuntimeError(f"invalid worker lock at {self.lock_path}") from exc
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                self.lock_path.unlink(missing_ok=True)
                fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            else:
                raise RuntimeError("worker already running")
        with os.fdopen(fd, "w") as handle:
            handle.write(str(os.getpid()))
        self._lock_acquired = True

    def _release_lock(self) -> None:
        if self.lock_path is None or not self._lock_acquired:
            return
        try:
            if self.lock_path.read_text().strip() == str(os.getpid()):
                self.lock_path.unlink(missing_ok=True)
        finally:
            self._lock_acquired = False

    def start(self) -> None:
        if self._started:
            return
        self._acquire_lock()
        self.collector.start()
        self.trainer.start()
        interval = max(300, int(self.settings.poll_seconds) * 5)
        self.scheduler.add_job(
            self._backfill_outcomes,
            "interval",
            seconds=interval,
            max_instances=1,
            coalesce=True,
        )
        self.scheduler.start()
        self._started = True

    def stop(self) -> None:
        self.stop_event.set()
        self.collector.stop()
        self.trainer.stop()
        try:
            self.scheduler.shutdown(wait=False)
        except SchedulerNotRunningError:
            pass
        self._release_lock()
        self._started = False

    def run(self) -> None:
        try:
            self.start()
            self.stop_event.wait()
        finally:
            self.stop()


def run_worker(settings: Settings | None = None, stop_event: threading.Event | None = None) -> None:
    """Build real dependencies and run the worker until ``stop_event`` is set."""
    settings = settings or Settings()
    repository = Repository(settings.db_path)
    adapters = default_adapters(settings)
    registry = (
        EntityRegistry.default() if hasattr(EntityRegistry, "default") else EntityRegistry({})
    )
    collector = Collector(settings, repository, adapters, registry)
    trainer = Trainer(repository, settings)
    stop_event = stop_event or threading.Event()
    _install_signal_handlers(stop_event)
    db_file = Path(settings.db_path)
    lock_path = db_file.with_name(f"{db_file.name}.worker.lock")
    Worker(
        settings, repository, collector, trainer, stop_event=stop_event, lock_path=lock_path
    ).run()
