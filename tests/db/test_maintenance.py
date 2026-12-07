import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import betdash.app.cli as cli
from betdash.config import Settings
from betdash.db import maintenance
from betdash.db.maintenance import prune_old_snapshots
from betdash.db.repository import Repository, Snapshot


def _snap(ts, uid="e1"):
    return Snapshot(
        event_uid=uid,
        bookmaker="bk",
        market="m",
        outcome="o",
        odds_decimal=2.0,
        observed_at=ts,
        source_event_id="s1",
        adapter_version="v1",
    )


def test_prune_old_snapshots_dry_run(tmp_path):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    recent = datetime.now(timezone.utc) - timedelta(days=1)
    repo.save_snapshots([_snap(old, "old"), _snap(recent, "new")])
    res = prune_old_snapshots(db, keep_days=90, dry_run=True)
    assert res["ok"] is True
    assert res["candidates"] == 1
    assert res["deleted"] == 0
    with repo.connection() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM odds_snapshots").fetchone()["c"]
    assert n == 2


def test_prune_old_snapshots_deletes(tmp_path):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    recent = datetime.now(timezone.utc) - timedelta(days=1)
    repo.save_snapshots([_snap(old, "old"), _snap(recent, "new")])
    res = prune_old_snapshots(db, keep_days=90, dry_run=False)
    assert res["ok"] is True
    assert res["deleted"] == 1
    with repo.connection() as conn:
        rows = conn.execute("SELECT event_uid FROM odds_snapshots").fetchall()
    assert [r["event_uid"] for r in rows] == ["new"]


def test_prune_cli(tmp_path, monkeypatch, capsys):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    repo.save_snapshots([_snap(old, "old")])
    monkeypatch.setattr(cli, "Settings", lambda: Settings(db_path=str(db)))
    rc = cli.main(["--prune-snapshots", "--keep-days", "90", "--dry-run"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["candidates"] == 1


def _short_lock_settings(monkeypatch, *, busy_timeout_ms=100, attempts=2, delay=0.01):
    monkeypatch.setattr(maintenance, "_BUSY_TIMEOUT_MS", busy_timeout_ms)
    monkeypatch.setattr(maintenance, "_RETRY_ATTEMPTS", attempts)
    monkeypatch.setattr(maintenance, "_RETRY_DELAY_SECONDS", delay)


def test_prune_waits_for_transient_writer_lock(tmp_path, monkeypatch):
    db = tmp_path / "transient.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    repo.save_snapshots([_snap(old, "old")])
    _short_lock_settings(monkeypatch, busy_timeout_ms=3000, attempts=1)

    blocker = sqlite3.connect(db, check_same_thread=False)
    blocker.execute("BEGIN IMMEDIATE")

    def release():
        time.sleep(0.2)
        blocker.commit()
        blocker.close()

    thread = threading.Thread(target=release)
    thread.start()
    try:
        res = prune_old_snapshots(db, keep_days=90, vacuum=False)
    finally:
        thread.join()

    assert res["ok"] is True
    assert res["deleted"] == 1


def test_prune_reports_locked_database_without_raising(tmp_path, monkeypatch):
    db = tmp_path / "locked.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    repo.save_snapshots([_snap(old, "old")])
    _short_lock_settings(monkeypatch)

    blocker = sqlite3.connect(db)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        res = prune_old_snapshots(db, keep_days=90, vacuum=False)
    finally:
        blocker.rollback()
        blocker.close()

    assert res["ok"] is False
    assert res["error"] == "database_locked"
    assert res["deleted"] == 0
    with repo.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM odds_snapshots").fetchone()[0] == 1


def test_prune_vacuum_flag_controls_compaction(tmp_path, monkeypatch):
    db = tmp_path / "vacuum.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    recent = datetime.now(timezone.utc) - timedelta(days=1)
    repo.save_snapshots([_snap(old, "old-1"), _snap(old, "old-2"), _snap(recent, "new")])
    calls = []
    monkeypatch.setattr(maintenance, "_compact", lambda conn: calls.append(True) or True)

    without = prune_old_snapshots(db, keep_days=90, vacuum=False)
    assert calls == []
    assert without["vacuum"] is False
    assert without["vacuumed"] is False

    repo.save_snapshots([_snap(old, "old-3")])
    with_vacuum = prune_old_snapshots(db, keep_days=90, vacuum=True)
    assert calls == [True]
    assert with_vacuum["vacuum"] is True
    assert with_vacuum["vacuumed"] is True


def test_prune_reports_actual_deleted_rowcount(tmp_path):
    db = tmp_path / "rowcount.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    repo.save_snapshots([_snap(old, "old-1"), _snap(old, "old-2")])
    with repo.connection() as conn:
        conn.execute(
            """
            CREATE TRIGGER skip_old_one BEFORE DELETE ON odds_snapshots
            WHEN old.event_uid = 'old-1'
            BEGIN SELECT RAISE(IGNORE); END
            """
        )
        conn.commit()

    res = prune_old_snapshots(db, keep_days=90, vacuum=False)

    assert res["candidates"] == 2
    assert res["deleted"] == 1
