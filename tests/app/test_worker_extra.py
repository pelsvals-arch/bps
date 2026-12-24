from __future__ import annotations

import signal
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from apscheduler.schedulers import SchedulerNotRunningError

from betdash.app import worker as worker_module
from betdash.app.worker import (
    Worker,
    _ece,
    _install_signal_handlers,
    _log_memory_usage,
    _memory_usage_kb,
    acquire_worker_lock,
    calibration_drift_report,
    release_worker_lock,
    run_worker,
    worker_lock_path,
)
from betdash.config import Settings


class FakeConnection(sqlite3.Connection):
    pass


@pytest.fixture(autouse=True)
def close_sqlite_connections(monkeypatch: pytest.MonkeyPatch):
    original_connect = sqlite3.connect
    connections: list[sqlite3.Connection] = []

    def tracked_connect(*args, **kwargs) -> sqlite3.Connection:
        connection = original_connect(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", tracked_connect)
    yield
    for connection in reversed(connections):
        connection.close()


def _repository(connection: sqlite3.Connection) -> SimpleNamespace:
    class Repo:
        def connection(self):
            return connection

    return Repo()


def _drift_db() -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute(
        "CREATE TABLE prediction_outcomes (model_prob REAL, actual INTEGER, settled_at TEXT)"
    )
    connection.execute("CREATE TABLE model_runs (metrics_json TEXT, created_at TEXT)")
    return connection


class FakeScheduler:
    def __init__(self, shutdown_error: Exception | None = None) -> None:
        self.jobs: list[tuple] = []
        self.started = False
        self.shutdown_calls: list[bool] = []
        self.shutdown_error = shutdown_error

    def add_job(self, func, trigger, **kwargs) -> None:
        self.jobs.append((func, trigger, kwargs))

    def start(self) -> None:
        self.started = True

    def shutdown(self, wait: bool = True) -> None:
        self.shutdown_calls.append(wait)
        if self.shutdown_error is not None:
            raise self.shutdown_error


class FakeComponent:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1


def _worker(
    tmp_path: Path, **overrides
) -> tuple[Worker, FakeScheduler, FakeComponent, FakeComponent]:
    settings = Settings(db_path=str(tmp_path / "db.sqlite"))
    scheduler = FakeScheduler()
    collector = FakeComponent()
    trainer = FakeComponent()
    kwargs = {
        "scheduler": scheduler,
        "lock_path": None,
        "stop_event": threading.Event(),
    }
    kwargs.update(overrides)
    worker = Worker(
        settings,
        _repository(sqlite3.connect(":memory:")),
        collector,
        trainer,
        **kwargs,
    )
    return worker, scheduler, collector, trainer


def test_ece_skips_malformed_rows() -> None:
    rows = [
        {"model_prob": "x", "actual": 1},
        SimpleNamespace(),
        {"model_prob": 0.9, "actual": 0},
    ]
    value = _ece(rows)
    assert value is None or isinstance(value, float)


def test_calibration_drift_uses_stored_model_ece() -> None:
    connection = _drift_db()
    connection.execute(
        "INSERT INTO model_runs VALUES (?, ?)", ('{"ece": 0.01}', "2026-12-01T00:00:00")
    )
    connection.execute(
        "INSERT INTO prediction_outcomes VALUES (?, ?, ?)",
        (0.95, 0, "2026-12-06T00:00:00+00:00"),
    )
    report = calibration_drift_report(_repository(connection), threshold=0.05)
    assert report["baseline_source"] == "model_runs.ece"
    assert report["drifted"] is True
    assert report["delta"] == pytest.approx(report["recent_ece"] - 0.01)


def test_calibration_drift_falls_back_when_metrics_are_invalid() -> None:
    connection = _drift_db()
    connection.execute("INSERT INTO model_runs VALUES (?, ?)", ("not-json", "2026-12-01"))
    connection.execute(
        "INSERT INTO prediction_outcomes VALUES (?, ?, ?)",
        (0.9, 0, "2026-11-01T00:00:00+00:00"),
    )
    connection.execute(
        "INSERT INTO prediction_outcomes VALUES (?, ?, ?)",
        (0.8, 1, "2026-12-06T00:00:00+00:00"),
    )
    report = calibration_drift_report(_repository(connection))
    assert report["baseline_source"] == "older_outcomes"
    assert report["delta"] == pytest.approx(report["recent_ece"] - report["baseline_ece"])


def test_calibration_drift_skips_unconvertible_stored_values() -> None:
    connection = _drift_db()
    connection.execute(
        "INSERT INTO model_runs VALUES (?, ?)",
        ('{"ece": "bad", "holdout_ece": 0.02}', "2026-12-01"),
    )
    connection.execute(
        "INSERT INTO prediction_outcomes VALUES (?, ?, ?)",
        (0.9, 0, "2026-12-06T00:00:00+00:00"),
    )
    report = calibration_drift_report(_repository(connection))
    assert report["baseline_source"] == "model_runs.holdout_ece"


def test_calibration_drift_without_inputs_is_not_drifted() -> None:
    report = calibration_drift_report(_repository(_drift_db()))
    assert report["baseline_source"] is None
    assert report["drifted"] is False
    assert report["delta"] is None


def test_memory_usage_reads_proc_status() -> None:
    rss, hwm = _memory_usage_kb()
    assert rss is not None and rss > 0
    assert hwm is not None and hwm > 0


def test_memory_usage_falls_back_when_proc_status_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken_open(*args, **kwargs):
        raise OSError("no proc")

    monkeypatch.setattr("builtins.open", broken_open)
    rss, hwm = _memory_usage_kb()
    assert rss is None
    assert isinstance(hwm, int)


def test_log_memory_usage_is_rate_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []
    monkeypatch.setattr(worker_module, "_memory_usage_kb", lambda: (100, 200))
    monkeypatch.setattr(worker_module.logger, "info", lambda *args, **kwargs: calls.append(True))
    monkeypatch.setattr(worker_module, "_last_rss_log_at", time.monotonic())
    _log_memory_usage()
    assert calls == []


def test_worker_lock_roundtrip_and_stale_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = worker_lock_path(tmp_path / "db.sqlite")
    assert path.name == "db.sqlite.worker.lock"
    assert acquire_worker_lock(path) is True
    assert path.read_text().strip() == str(__import__("os").getpid())
    assert acquire_worker_lock(path) is False
    release_worker_lock(path)
    assert not path.exists()

    path.write_text("999999")
    monkeypatch.setattr(
        worker_module.os, "kill", lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError())
    )
    assert acquire_worker_lock(path) is True
    release_worker_lock(path)


def test_worker_lock_stale_race_returns_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "db.sqlite.worker.lock"
    path.write_text("999999")
    monkeypatch.setattr(
        worker_module.os, "kill", lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError())
    )
    monkeypatch.setattr(Path, "unlink", lambda self, **kwargs: None)
    assert acquire_worker_lock(path) is False


def test_worker_lock_with_invalid_content_is_treated_as_stale(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite.worker.lock"
    path.write_text("not-a-pid")
    assert acquire_worker_lock(path) is True
    try:
        # The corrupt placeholder was replaced by a live pid.
        assert path.read_text(encoding="utf-8").strip() != "not-a-pid"
    finally:
        release_worker_lock(path)


def test_release_worker_lock_ignores_foreign_and_missing_files(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite.worker.lock"
    path.write_text("1")
    release_worker_lock(path)
    assert path.exists()
    release_worker_lock(tmp_path / "missing.lock")


def test_signal_handlers_request_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    registered: dict[int, object] = {}
    monkeypatch.setattr(
        worker_module.signal,
        "signal",
        lambda signum, handler: registered.__setitem__(signum, handler),
    )
    event = threading.Event()
    _install_signal_handlers(event)
    assert set(registered) == {signal.SIGTERM, signal.SIGINT}
    registered[signal.SIGTERM](signal.SIGTERM, None)  # type: ignore[operator]
    assert event.is_set()


def test_scheduled_jobs_swallow_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker, _, _, _ = _worker(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(worker_module, "ingest_recent_results", boom)
    monkeypatch.setattr(worker_module, "link_prediction_results", boom)
    monkeypatch.setattr(worker_module, "backfill_prediction_outcomes", boom)
    monkeypatch.setattr(worker_module, "refresh_closing_lines", boom)
    monkeypatch.setattr(worker_module, "backfill_clv", boom)
    worker._backfill_outcomes()
    worker._refresh_closing_lines()
    worker._backfill_clv()


def test_backfill_outcomes_links_before_settling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker, _, _, _ = _worker(tmp_path)
    calls: list[str] = []
    monkeypatch.setattr(
        worker_module,
        "ingest_recent_results",
        lambda repo, days=2: calls.append("fetch") or {"stored": 1},
    )
    monkeypatch.setattr(
        worker_module,
        "link_prediction_results",
        lambda repo: calls.append("link") or {"linked": 1, "skipped": 0},
    )
    monkeypatch.setattr(
        worker_module,
        "backfill_prediction_outcomes",
        lambda repo: calls.append("settle") or {"settled": 1, "skipped": 0},
    )
    worker._backfill_outcomes()
    assert calls == ["fetch", "link", "settle"]


def test_scheduled_jobs_log_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker, _, _, _ = _worker(tmp_path)
    monkeypatch.setattr(worker_module, "refresh_closing_lines", lambda repo: 3)
    monkeypatch.setattr(worker_module, "backfill_clv", lambda repo: 4)
    worker._refresh_closing_lines()
    worker._backfill_clv()


class _VacuumConnection:
    def __init__(self, checkpoint: tuple | None = None, error_on: str | None = None) -> None:
        self.checkpoint = checkpoint
        self.error_on = error_on
        self.closed = False

    def execute(self, sql: str, *args):
        if self.error_on and self.error_on in sql:
            raise sqlite3.Error("boom")
        if "wal_checkpoint" in sql:
            return self
        return self

    def fetchone(self):
        return self.checkpoint

    def commit(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def test_vacuum_if_idle_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker, _, _, _ = _worker(tmp_path)
    assert worker._vacuum_if_idle() is False

    db = tmp_path / "db.sqlite"
    db.touch()
    monkeypatch.setattr(
        worker_module.sqlite3, "connect", lambda *a, **k: (_ for _ in ()).throw(sqlite3.Error())
    )
    assert worker._vacuum_if_idle() is False

    busy = _VacuumConnection(checkpoint=(1, 0, 0))
    monkeypatch.setattr(worker_module.sqlite3, "connect", lambda *a, **k: busy)
    assert worker._vacuum_if_idle() is False
    assert busy.closed is True

    failing = _VacuumConnection(error_on="VACUUM")
    monkeypatch.setattr(worker_module.sqlite3, "connect", lambda *a, **k: failing)
    assert worker._vacuum_if_idle() is False

    monkeypatch.setattr(worker_module.sqlite3, "connect", lambda *a, **k: _VacuumConnection())
    assert worker._vacuum_if_idle() is True


def test_run_maintenance_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker, _, _, _ = _worker(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(worker_module, "prune_old_snapshots", boom)
    worker._run_maintenance()

    monkeypatch.setattr(
        worker_module, "prune_old_snapshots", lambda *a, **k: {"ok": False, "error": "locked"}
    )
    worker._run_maintenance()

    monkeypatch.setattr(
        worker_module,
        "prune_old_snapshots",
        lambda *a, **k: {"ok": True, "vacuumed": True, "deleted": 0},
    )
    worker._run_maintenance()

    monkeypatch.setattr(
        worker_module, "prune_old_snapshots", lambda *a, **k: {"ok": True, "deleted": 0}
    )
    monkeypatch.setattr(worker, "_vacuum_if_idle", lambda: True)
    worker._run_maintenance()


def test_check_calibration_drift_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker, _, _, _ = _worker(tmp_path)
    alerts: list[tuple] = []
    monkeypatch.setattr(worker_module, "emit_alert", lambda *a, **k: alerts.append((a, k)))

    def boom(repo):
        raise RuntimeError("boom")

    monkeypatch.setattr(worker_module, "calibration_drift_report", boom)
    worker._check_calibration_drift()
    assert alerts == []

    monkeypatch.setattr(worker_module, "calibration_drift_report", lambda repo: {"drifted": False})
    worker._check_calibration_drift()
    assert alerts == []

    report = {
        "drifted": True,
        "recent_ece": 0.2,
        "baseline_ece": 0.1,
        "delta": 0.1,
        "threshold": 0.05,
    }
    monkeypatch.setattr(worker_module, "calibration_drift_report", lambda repo: report)
    worker._check_calibration_drift()
    assert len(alerts) == 1
    assert alerts[0][0][1] == "calibration_drift"


def test_prune_snapshots_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker, _, _, _ = _worker(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(worker_module, "prune_old_snapshots", boom)
    worker._prune_snapshots()

    monkeypatch.setattr(worker_module, "prune_old_snapshots", lambda *a, **k: {"ok": False})
    worker._prune_snapshots()

    monkeypatch.setattr(
        worker_module,
        "prune_old_snapshots",
        lambda *a, **k: {"ok": True, "deleted": 5, "keep_days": 90},
    )
    worker._prune_snapshots()


def test_worker_lock_helpers_on_the_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = tmp_path / "lock"
    worker, _, _, _ = _worker(tmp_path, lock_path=lock_path)
    monkeypatch.setattr(worker_module, "acquire_worker_lock", lambda path: False)
    with pytest.raises(RuntimeError, match="already running"):
        worker._acquire_lock()

    monkeypatch.setattr(worker_module, "acquire_worker_lock", lambda path: True)
    released: list[Path] = []
    monkeypatch.setattr(worker_module, "release_worker_lock", released.append)
    worker._acquire_lock()
    worker._release_lock()
    worker._release_lock()
    assert released == [lock_path]

    no_lock, _, _, _ = _worker(tmp_path)
    no_lock._acquire_lock()
    no_lock._release_lock()


def test_start_registers_jobs_once(tmp_path: Path) -> None:
    worker, scheduler, collector, trainer = _worker(tmp_path)
    worker.start()
    worker.start()

    assert scheduler.started is True
    assert collector.started == 1
    assert trainer.started == 1
    triggers = [(trigger, kwargs.get("max_instances")) for _, trigger, kwargs in scheduler.jobs]
    assert triggers == [
        ("cron", 1),
        ("cron", 1),
        ("cron", 1),
        ("cron", 1),
        ("interval", 1),
        ("interval", 1),
        ("cron", 1),
        ("cron", 1),
    ]


def test_shutdown_swallows_not_running(tmp_path: Path) -> None:
    scheduler = FakeScheduler(shutdown_error=SchedulerNotRunningError())
    worker, _, _, _ = _worker(tmp_path, scheduler=scheduler)
    worker._shutdown_scheduler()
    assert scheduler.shutdown_calls == [False]


def test_stop_bounded_logs_errors_and_timeouts(tmp_path: Path) -> None:
    worker, _, _, _ = _worker(tmp_path, stop_timeout=0.01)

    def boom() -> None:
        raise RuntimeError("boom")

    worker._stop_bounded("boom", boom)
    worker._stop_bounded("slow", lambda: time.sleep(0.2))


def test_stop_releases_lock_and_resets_state(tmp_path: Path) -> None:
    released: list[Path] = []
    lock_path = tmp_path / "lock"
    worker, scheduler, collector, trainer = _worker(tmp_path, lock_path=lock_path)
    worker._lock_acquired = True
    worker._started = True
    import betdash.app.worker as module

    original = module.release_worker_lock
    module.release_worker_lock = released.append
    try:
        worker.stop()
    finally:
        module.release_worker_lock = original
    assert released == [lock_path]
    assert worker._started is False
    assert collector.stopped == 1
    assert trainer.stopped == 1
    assert scheduler.shutdown_calls == [False]


def test_run_starts_and_stops(tmp_path: Path) -> None:
    worker, _, _, _ = _worker(tmp_path)
    calls: list[str] = []
    worker.start = lambda: calls.append("start")  # type: ignore[method-assign]
    worker.stop = lambda: calls.append("stop")  # type: ignore[method-assign]
    worker.stop_event.set()
    worker.run()
    assert calls == ["start", "stop"]


def test_run_worker_builds_dependencies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    built: dict = {}

    class FakeRepository:
        def __init__(self, path):
            built["repository"] = path

    class FakeCollector:
        def __init__(self, settings, repository, adapters, registry):
            built["collector"] = True

    class FakeTrainer:
        def __init__(self, repository, settings, heavy_work=True):
            built["trainer"] = True

    class FakeWorker:
        def __init__(
            self, settings, repository, collector, trainer, stop_event=None, lock_path=None
        ):
            built["lock_path"] = lock_path
            built["stop_event"] = stop_event

        def run(self):
            built["ran"] = True

    monkeypatch.setattr(worker_module, "Repository", FakeRepository)
    monkeypatch.setattr(worker_module, "default_adapters", lambda settings: [])
    monkeypatch.setattr(worker_module, "Collector", FakeCollector)
    monkeypatch.setattr(worker_module, "Trainer", FakeTrainer)
    monkeypatch.setattr(worker_module, "Worker", FakeWorker)
    monkeypatch.setattr(worker_module, "_install_signal_handlers", lambda event: None)
    settings = Settings(db_path=str(tmp_path / "db.sqlite"))

    run_worker(settings)

    assert built["repository"] == settings.db_path
    assert built["collector"] is True
    assert built["trainer"] is True
    assert built["ran"] is True
    assert built["lock_path"] == worker_lock_path(settings.db_path)
