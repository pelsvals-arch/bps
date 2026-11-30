"""Long-running worker for collection, training, and outcome backfill."""

from __future__ import annotations

import logging
import threading
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler

from betdash.analytics.prediction_outcomes import backfill_prediction_outcomes
from betdash.app.dashboard import default_adapters
from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.ingest.collector import Collector
from betdash.models.trainer import Trainer
from betdash.normalize import EntityRegistry

logger = logging.getLogger(__name__)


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

    def _backfill_outcomes(self) -> None:
        try:
            backfill_prediction_outcomes(self.repository)
        except Exception:
            logger.exception("worker: outcome backfill failed")

    def start(self) -> None:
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

    def stop(self) -> None:
        self.collector.stop()
        self.trainer.stop()
        self.scheduler.shutdown(wait=False)

    def run(self) -> None:
        self.start()
        try:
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
    Worker(settings, repository, collector, trainer, stop_event=stop_event).run()
