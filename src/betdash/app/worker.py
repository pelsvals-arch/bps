"""Long-running worker for collection, training, and outcome backfill."""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from apscheduler.schedulers import SchedulerNotRunningError
from apscheduler.schedulers.background import BackgroundScheduler

from betdash.analytics.prediction_outcomes import backfill_prediction_outcomes
from betdash.app.dashboard import default_adapters
from betdash.config import Settings
from betdash.db.maintenance import prune_old_snapshots
from betdash.db.repository import Repository
from betdash.ingest.collector import Collector
from betdash.models.trainer import Trainer
from betdash.normalize import EntityRegistry

logger = logging.getLogger(__name__)

_RSS_LOG_INTERVAL_SECONDS = 300.0
_rss_log_lock = threading.Lock()
_last_rss_log_at: float | None = None


def _memory_usage_kb() -> tuple[int | None, int | None]:
    """Return (VmRSS, VmHWM) in KiB, falling back to getrusage's peak."""
    try:
        values: dict[str, int] = {}
        with open("/proc/self/status", encoding="utf-8") as handle:
            for line in handle:
                key, _, value = line.partition(":")
                if key in {"VmRSS", "VmHWM"}:
                    values[key] = int(value.split()[0])
        if values.get("VmRSS") is not None:
            return values.get("VmRSS"), values.get("VmHWM")
    except (OSError, ValueError):
        logger.debug("worker: failed to read /proc/self/status", exc_info=True)
    try:
        import resource

        peak_kb = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        if sys.platform == "darwin":  # ru_maxrss is bytes on macOS
            peak_kb //= 1024
        return None, peak_kb
    except Exception:
        logger.debug("worker: failed to read process memory usage", exc_info=True)
        return None, None


def _log_memory_usage() -> None:
    """Log RSS/peak RSS at most once per interval from any scheduler thread."""
    global _last_rss_log_at
    now = time.monotonic()
    with _rss_log_lock:
        if _last_rss_log_at is not None and now - _last_rss_log_at < _RSS_LOG_INTERVAL_SECONDS:
            return
        _last_rss_log_at = now
    rss_kb, hwm_kb = _memory_usage_kb()
    logger.info(
        "worker: memory rss_mb=%s hwm_mb=%s",
        f"{rss_kb / 1024:.1f}" if rss_kb is not None else "n/a",
        f"{hwm_kb / 1024:.1f}" if hwm_kb is not None else "n/a",
    )


def worker_lock_path(db_path: str | Path) -> Path:
    """Path of the pid lock shared by the worker and dashboard runtimes."""
    db_file = Path(db_path)
    return db_file.with_name(f"{db_file.name}.worker.lock")


def acquire_worker_lock(lock_path: Path) -> bool:
    """Try to claim ``lock_path`` for this process.

    Returns False when another live process holds it. A stale lock (dead pid)
    is replaced.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            pid = int(lock_path.read_text().strip())
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"invalid worker lock at {lock_path}") from exc
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            lock_path.unlink(missing_ok=True)
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                return False
        else:
            return False
    with os.fdopen(fd, "w") as handle:
        handle.write(str(os.getpid()))
    return True


def release_worker_lock(lock_path: Path) -> None:
    """Remove ``lock_path`` when this process owns it."""
    try:
        if lock_path.read_text().strip() == str(os.getpid()):
            lock_path.unlink(missing_ok=True)
    except OSError:
        logger.debug("worker: failed to release lock %s", lock_path, exc_info=True)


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
        stop_timeout: float = 5.0,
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
        self.stop_timeout = stop_timeout

    def _backfill_outcomes(self) -> None:
        try:
            backfill_prediction_outcomes(self.repository)
        except Exception:
            logger.exception("worker: outcome backfill failed")

    def _prune_snapshots(self) -> None:
        """Apply snapshot retention without blocking writers with VACUUM."""
        try:
            result = prune_old_snapshots(
                self.settings.db_path,
                keep_days=self.settings.snapshot_keep_days,
                vacuum=False,
            )
        except Exception:
            logger.exception("worker: snapshot retention failed")
            return
        if not result.get("ok"):
            logger.warning("worker: snapshot retention skipped: %s", result)
        elif result.get("deleted"):
            logger.info(
                "worker: pruned %s snapshots older than %s days",
                result["deleted"],
                result["keep_days"],
            )

    def _acquire_lock(self) -> None:
        if self.lock_path is None:
            return
        if not acquire_worker_lock(self.lock_path):
            raise RuntimeError("worker already running")
        self._lock_acquired = True

    def _release_lock(self) -> None:
        if self.lock_path is None or not self._lock_acquired:
            return
        release_worker_lock(self.lock_path)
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
        self.scheduler.add_job(
            _log_memory_usage,
            "interval",
            seconds=_RSS_LOG_INTERVAL_SECONDS,
            max_instances=1,
            coalesce=True,
        )
        self.scheduler.add_job(
            self._prune_snapshots,
            "interval",
            seconds=max(3600, int(self.settings.snapshot_prune_interval_hours) * 3600),
            max_instances=1,
            coalesce=True,
        )
        self.scheduler.start()
        self._started = True

    def _shutdown_scheduler(self) -> None:
        try:
            self.scheduler.shutdown(wait=False)
        except SchedulerNotRunningError:
            pass

    def _stop_bounded(self, name: str, stop: Callable[[], None]) -> None:
        """Run a component shutdown without letting it block the worker."""

        def run() -> None:
            try:
                stop()
            except Exception:
                logger.exception("worker: %s stop failed", name)

        thread = threading.Thread(target=run, name=f"betdash-worker-stop-{name}", daemon=True)
        thread.start()
        thread.join(self.stop_timeout)
        if thread.is_alive():
            logger.warning("worker: %s stop did not finish within %.1fs", name, self.stop_timeout)

    def stop(self) -> None:
        self.stop_event.set()
        self._stop_bounded("scheduler", self._shutdown_scheduler)
        self._stop_bounded("collector", self.collector.stop)
        self._stop_bounded("trainer", self.trainer.stop)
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
    lock_path = worker_lock_path(settings.db_path)
    Worker(
        settings, repository, collector, trainer, stop_event=stop_event, lock_path=lock_path
    ).run()
