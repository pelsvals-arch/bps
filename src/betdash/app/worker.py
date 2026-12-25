"""Long-running worker for collection, training, and outcome backfill."""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import signal
import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from apscheduler.schedulers import SchedulerNotRunningError
from apscheduler.schedulers.background import BackgroundScheduler

from betdash.analytics.prediction_links import link_prediction_results
from betdash.analytics.prediction_outcomes import backfill_prediction_outcomes
from betdash.app.dashboard import default_adapters
from betdash.backtest.closing import refresh_closing_lines
from betdash.backtest.clv import backfill_clv
from betdash.config import Settings
from betdash.db.canonical_dedup import dedup_canonical_events
from betdash.db.maintenance import (
    compact_snapshots,
    prune_old_snapshots,
    prune_prediction_artifacts,
)
from betdash.db.repository import Repository, checkpoint_wal
from betdash.ingest.collector import Collector, emit_alert
from betdash.live.tennis_explorer import ingest_recent_results
from betdash.logging_setup import configure_logging
from betdash.models.trainer import Trainer
from betdash.normalize import EntityRegistry

logger = logging.getLogger(__name__)

_RSS_LOG_INTERVAL_SECONDS = 300.0
# Distinct minute-of-hour slots keep the hourly SQLite writers from colliding
# with each other and with the collector's poll cycle.
_CLOSING_LINES_MINUTE = 5
_CLV_MINUTE = 20
_OUTCOMES_MINUTE = 35
_MAINTENANCE_MINUTE = 40
_WAL_CHECKPOINT_MINUTE = 50
_CALIBRATION_DRIFT_THRESHOLD = 0.05
_CALIBRATION_DRIFT_WINDOW_DAYS = 30
_STORED_ECE_KEYS = ("ece", "holdout_ece", "oof_ece", "calibration_ece")
_rss_log_lock = threading.Lock()
_last_rss_log_at: float | None = None


def _ece(rows) -> float | None:
    """Stream a cursor/iterator of rows into an ECE without materializing them."""
    buckets = [[0.0, 0.0, 0.0] for _ in range(10)]  # sum_pred, sum_actual, count
    total = 0
    for row in rows:
        try:
            prob = float(row["model_prob"])
            actual = int(row["actual"])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(prob) or actual not in (0, 1):
            continue
        prob = min(max(prob, 1e-6), 1.0 - 1e-6)
        idx = min(9, int(prob * 10))
        buckets[idx][0] += prob
        buckets[idx][1] += actual
        buckets[idx][2] += 1
        total += 1
    if total <= 0:
        return None
    ece = 0.0
    for b in buckets:
        n = b[2]
        if n <= 0:
            continue
        ece += n * abs(b[0] / n - b[1] / n)
    return ece / total


def calibration_drift_report(
    repository: Any,
    days: int = _CALIBRATION_DRIFT_WINDOW_DAYS,
    threshold: float = _CALIBRATION_DRIFT_THRESHOLD,
) -> dict[str, Any]:
    """Compare recent settled-prediction ECE with the stored model ECE.

    The baseline is the latest model run's stored ECE when present, otherwise the
    ECE of outcomes settled before the recent window. Missing inputs yield a
    non-drifted report with ``baseline_source=None`` instead of an alert.

    Rows are streamed from the cursor instead of being materialized, so a long-
    running database does not cause an unbounded memory spike on every hourly
    drift check.
    """

    cutoff = (datetime.now(UTC) - timedelta(days=max(1, int(days)))).isoformat()
    with repository.connection() as connection:
        columns = {
            str(row[1])
            for row in connection.execute("PRAGMA table_info(prediction_outcomes)").fetchall()
        }
        # Older/fake schemas may lack the market column; only filter when it is
        # present so drift checks stay match_winner-only on real databases.
        market_filter = "AND market = 'match_winner' " if "market" in columns else ""
        recent_count = connection.execute(
            "SELECT COUNT(*) FROM prediction_outcomes "
            f"WHERE julianday(settled_at) >= julianday(?) {market_filter}",
            (cutoff,),
        ).fetchone()
        n_recent = int(recent_count[0]) if recent_count is not None else 0
        recent_ece = _ece(
            connection.execute(
                "SELECT model_prob, actual FROM prediction_outcomes "
                f"WHERE julianday(settled_at) >= julianday(?) {market_filter}",
                (cutoff,),
            )
        )
        run = connection.execute(
            "SELECT metrics_json FROM model_runs ORDER BY created_at DESC, rowid DESC LIMIT 1"
        ).fetchone()
        baseline_ece: float | None = None
        baseline_source: str | None = None
        if run is not None and run["metrics_json"]:
            try:
                metrics = json.loads(run["metrics_json"])
            except (TypeError, ValueError):
                metrics = {}
            if isinstance(metrics, dict):
                for key in _STORED_ECE_KEYS:
                    value = metrics.get(key)
                    if value is None:
                        continue
                    try:
                        baseline_ece = float(value)
                    except (TypeError, ValueError):
                        continue
                    baseline_source = f"model_runs.{key}"
                    break
        if baseline_ece is None:
            baseline_ece = _ece(
                connection.execute(
                    "SELECT model_prob, actual FROM prediction_outcomes "
                    f"WHERE julianday(settled_at) < julianday(?) {market_filter}",
                    (cutoff,),
                )
            )
            baseline_source = "older_outcomes" if baseline_ece is not None else None
    report: dict[str, Any] = {
        "n_recent": n_recent,
        "recent_ece": recent_ece,
        "baseline_ece": baseline_ece,
        "baseline_source": baseline_source,
        "delta": None,
        "threshold": float(threshold),
        "drifted": False,
    }
    if recent_ece is None or baseline_ece is None:
        return report
    delta = recent_ece - baseline_ece
    report["delta"] = delta
    report["drifted"] = delta > float(threshold)
    return report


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
        except (OSError, ValueError):
            # Corrupt/unparseable lock is treated as stale and discarded.
            lock_path.unlink(missing_ok=True)
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                return False
            with os.fdopen(fd, "w") as handle:
                handle.write(str(os.getpid()))
            return True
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

    def request_stop(signum, frame):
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
            # Nothing else fetches new match results, so settlement would stall
            # forever without this hourly refresh.
            results = ingest_recent_results(self.repository, days=2)
            if results.get("stored"):
                logger.info("worker: stored %d new results", results["stored"])
            links = link_prediction_results(self.repository)
            if links.get("linked"):
                logger.info("worker: linked %d predictions to results", links["linked"])
            backfill_prediction_outcomes(self.repository)
        except Exception:
            logger.exception("worker: outcome backfill failed")

    def _refresh_closing_lines(self) -> None:
        try:
            written = refresh_closing_lines(self.repository)
        except Exception:
            logger.exception("worker: closing-lines refresh failed")
            return
        logger.info("worker: closing lines refreshed (%d rows)", written)

    def _backfill_clv(self) -> None:
        try:
            filled = backfill_clv(self.repository)
        except Exception:
            logger.exception("worker: CLV backfill failed")
            return
        logger.info("worker: CLV backfilled for %d predictions", filled)


    def _checkpoint_wal(self) -> None:
        """Move WAL frames into the database, then shrink the file if idle.

        PASSIVE never waits on readers. TRUNCATE runs only when that call
        reports busy=0, so the -wal file is cut back to the journal size
        limit without blocking a live poll.
        """
        try:
            row = checkpoint_wal(self.settings.db_path)
        except sqlite3.Error:
            logger.exception("worker: WAL checkpoint failed")
            return
        if row is None:
            return
        busy, wal_pages, checkpointed = row
        truncated = False
        if busy == 0 and wal_pages > 0:
            try:
                truncated_row = checkpoint_wal(self.settings.db_path, mode="TRUNCATE")
            except sqlite3.Error:
                logger.exception("worker: WAL truncate failed")
                truncated_row = None
            truncated = truncated_row is not None and truncated_row[0] == 0
        logger.info(
            "worker: WAL checkpoint passive busy=%s wal_pages=%s checkpointed=%s truncated=%s",
            busy,
            wal_pages,
            checkpointed,
            truncated,
        )

    def _vacuum_if_idle(self) -> bool:
        """VACUUM only when no other connection is using the database."""
        if not Path(self.settings.db_path).exists():
            return False
        try:
            connection = sqlite3.connect(self.settings.db_path, timeout=5.0)
            connection.execute("PRAGMA busy_timeout = 5000")
            connection.execute("PRAGMA foreign_keys = ON")
        except sqlite3.Error:
            return False
        try:
            checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if checkpoint and int(checkpoint[0]):
                # A busy checkpoint means a live reader/writer; VACUUM would block it.
                return False
            connection.execute("VACUUM")
            connection.commit()
            return True
        except sqlite3.Error:
            return False
        finally:
            connection.close()

    def _run_maintenance(self) -> None:
        """Daily compaction + retention + VACUUM; skipped while DB is busy."""
        try:
            compact = compact_snapshots(self.settings.db_path, dry_run=False, vacuum=False)
        except Exception:
            compact = {"ok": False, "error": "exception"}
            logger.exception("worker: daily snapshot compaction failed")
        if compact.get("ok"):
            logger.info(
                "worker: compacted repeated snapshots deleted=%s candidates=%s",
                compact.get("deleted"),
                compact.get("candidates"),
            )
        else:
            logger.warning("worker: snapshot compaction skipped: %s", compact)

        try:
            artifacts = prune_prediction_artifacts(
                self.settings.db_path,
                keep_days=int(getattr(self.settings, "prediction_artifact_keep_days", 90)),
                dry_run=False,
                vacuum=False,
            )
        except Exception:
            artifacts = {"ok": False, "error": "exception"}
            logger.exception("worker: prediction artifact retention failed")

        if getattr(self.settings, "dedup_auto_apply", True):
            try:
                dedup = dedup_canonical_events(self.settings.db_path, dry_run=False)
            except Exception:
                dedup = {"ok": False, "error": "exception"}
                logger.exception("worker: canonical event dedup failed")
        else:
            dedup = {"ok": True, "skipped": "disabled"}

        try:
            result = prune_old_snapshots(
                self.settings.db_path,
                keep_days=self.settings.snapshot_keep_days,
                vacuum=True,
            )
        except Exception:
            logger.exception("worker: daily maintenance failed")
            return
        if not result.get("ok"):
            logger.warning("worker: daily maintenance skipped: %s", result.get("error") or result)
            return
        vacuumed = bool(result.get("vacuumed"))
        if not vacuumed:
            # Retention only compacts after deletions; keep the daily VACUUM
            # even when there was nothing to prune.
            vacuumed = self._vacuum_if_idle()
        logger.info(
            "worker: daily maintenance deleted=%s vacuumed=%s compacted=%s artifacts=%s dedup=%s",
            result.get("deleted"),
            vacuumed,
            compact.get("deleted") if compact.get("ok") else 0,
            artifacts.get("deleted") if isinstance(artifacts, dict) else artifacts,
            dedup.get("merged_losers") if dedup.get("ok") else dedup,
        )

    def _check_calibration_drift(self) -> None:
        try:
            report = calibration_drift_report(self.repository)
        except Exception:
            logger.exception("worker: calibration drift check failed")
            return
        if not report.get("drifted"):
            logger.info("worker: calibration drift check: %s", report)
            return
        message = (
            f"calibration drift: recent ECE {report['recent_ece']:.3f} vs "
            f"baseline {report['baseline_ece']:.3f} (delta {report['delta']:.3f} > "
            f"{report['threshold']:.3f})"
        )
        logger.warning("worker: %s", message)
        emit_alert(self.settings, "calibration_drift", message, **report)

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
        # Heavy writers run hourly rather than every poll, and each gets its own
        # minute-of-hour slot. When they shared a trigger they all woke together,
        # held SQLite's single write lock for minutes and made the collector
        # exhaust its retry budget ("database is locked" -> dropped snapshots).
        self.scheduler.add_job(
            self._refresh_closing_lines,
            "cron",
            minute=_CLOSING_LINES_MINUTE,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._backfill_clv,
            "cron",
            minute=_CLV_MINUTE,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._backfill_outcomes,
            "cron",
            minute=_OUTCOMES_MINUTE,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._checkpoint_wal,
            "cron",
            minute=_WAL_CHECKPOINT_MINUTE,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
            replace_existing=True,
        )
        self.scheduler.add_job(
            _log_memory_usage,
            "interval",
            seconds=_RSS_LOG_INTERVAL_SECONDS,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._prune_snapshots,
            "interval",
            seconds=max(3600, int(self.settings.snapshot_prune_interval_hours) * 3600),
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._run_maintenance,
            "cron",
            hour=4,
            minute=_MAINTENANCE_MINUTE,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._check_calibration_drift,
            "cron",
            day_of_week="mon",
            hour=5,
            minute=0,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
            replace_existing=True,
        )
        self.scheduler.start()
        self._started = True

    def _shutdown_scheduler(self) -> None:
        with contextlib.suppress(SchedulerNotRunningError):
            self.scheduler.shutdown(wait=False)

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
    configure_logging()
    settings = settings or Settings()
    repository = Repository(settings.db_path)
    adapters = default_adapters(settings)
    registry = (
        EntityRegistry.default() if hasattr(EntityRegistry, "default") else EntityRegistry({})
    )
    collector = Collector(settings, repository, adapters, registry)
    trainer = Trainer(repository, settings, heavy_work=False)
    stop_event = stop_event or threading.Event()
    _install_signal_handlers(stop_event)
    lock_path = worker_lock_path(settings.db_path)
    Worker(
        settings, repository, collector, trainer, stop_event=stop_event, lock_path=lock_path
    ).run()
