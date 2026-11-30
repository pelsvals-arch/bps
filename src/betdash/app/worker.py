"""Long-running worker for collection, training, and outcome backfill."""

from __future__ import annotations

import logging
import signal
import threading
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
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.collector = collector
        self.trainer = trainer
        self.scheduler = scheduler if scheduler is not None else BackgroundScheduler()
        self.stop_event = stop_event if stop_event is not None else threading.Event()
        self._started = False

    def _backfill_outcomes(self) -> None:
        try:
            backfill_prediction_outcomes(self.repository)
        except Exception:
            logger.exception("worker: outcome backfill failed")

    def start(self) -> None:
        if self._started:
            return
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
    registry = EntityRegistry({})
    collector = Collector(settings, repository, adapters, registry)
    trainer = Trainer(repository, settings)
    stop_event = stop_event or threading.Event()
    _install_signal_handlers(stop_event)
    Worker(settings, repository, collector, trainer, stop_event=stop_event).run()
