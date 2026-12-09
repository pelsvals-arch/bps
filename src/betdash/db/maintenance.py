"""DB maintenance: retention/compaction helpers."""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_BUSY_TIMEOUT_MS = 30_000
_RETRY_ATTEMPTS = 3
_RETRY_DELAY_SECONDS = 0.5


def _connect(path: Path) -> sqlite3.Connection:
    """Open a maintenance connection that waits instead of failing instantly."""
    conn = sqlite3.connect(path, timeout=_BUSY_TIMEOUT_MS / 1000.0)
    conn.execute(f"PRAGMA busy_timeout = {int(_BUSY_TIMEOUT_MS)}")
    return conn


def _is_busy_error(exc: sqlite3.OperationalError) -> bool:
    message = str(exc).casefold()
    return "locked" in message or "busy" in message


def _execute_busy_retry(
    conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()
) -> sqlite3.Cursor:
    """Run one statement, retrying while another connection holds the lock."""
    for attempt in range(1, _RETRY_ATTEMPTS + 1):
        try:
            return conn.execute(sql, params)
        except sqlite3.OperationalError as exc:
            if not _is_busy_error(exc) or attempt == _RETRY_ATTEMPTS:
                raise
            time.sleep(_RETRY_DELAY_SECONDS * attempt)
    raise AssertionError("unreachable")  # pragma: no cover - loop returns or raises


def _delete_expired(conn: sqlite3.Connection, cutoff: str) -> int:
    """Delete expired rows and return the number actually removed."""
    for attempt in range(1, _RETRY_ATTEMPTS + 1):
        try:
            cursor = conn.execute("DELETE FROM odds_snapshots WHERE observed_at < ?", (cutoff,))
            conn.commit()
            return max(0, int(cursor.rowcount))
        except sqlite3.OperationalError as exc:
            conn.rollback()
            if not _is_busy_error(exc) or attempt == _RETRY_ATTEMPTS:
                raise
            time.sleep(_RETRY_DELAY_SECONDS * attempt)
    return 0  # pragma: no cover - loop returns or raises


def _compact(conn: sqlite3.Connection) -> bool:
    """Checkpoint and vacuum only when no other connection is using the DB."""
    try:
        row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    except sqlite3.OperationalError:
        return False
    if row and int(row[0]):
        # A busy checkpoint means a live reader/writer; VACUUM would block it.
        return False
    try:
        conn.execute("VACUUM")
        conn.commit()
    except sqlite3.OperationalError:
        return False
    return True


def _locked_result(
    path: Path,
    keep_days: int,
    cutoff: str,
    candidates: int,
    dry_run: bool,
    vacuum: bool,
) -> dict[str, Any]:
    return {
        "ok": False,
        "error": "database_locked",
        "db_path": str(path),
        "keep_days": keep_days,
        "cutoff": cutoff,
        "candidates": candidates,
        "deleted": 0,
        "dry_run": dry_run,
        "vacuum": vacuum,
    }


def prune_old_snapshots(
    db_path: str | Path,
    keep_days: int = 90,
    dry_run: bool = False,
    vacuum: bool = True,
) -> dict[str, Any]:
    if keep_days < 1:
        return {"ok": False, "error": "keep_days_must_be_positive"}
    path = Path(db_path)
    if not path.exists():
        return {"ok": False, "error": "db_not_found", "db_path": str(path)}
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat(
        timespec="microseconds"
    )
    conn = _connect(path)
    try:
        candidates = 0
        try:
            row = _execute_busy_retry(
                conn, "SELECT COUNT(*) FROM odds_snapshots WHERE observed_at < ?", (cutoff,)
            ).fetchone()
            candidates = int(row[0] if row else 0)
        except sqlite3.OperationalError as exc:
            if not _is_busy_error(exc):
                raise
            return _locked_result(path, keep_days, cutoff, candidates, dry_run, vacuum)
        deleted = 0
        vacuumed = False
        if not dry_run and candidates:
            try:
                deleted = _delete_expired(conn, cutoff)
            except sqlite3.OperationalError as exc:
                conn.rollback()
                if not _is_busy_error(exc):
                    raise
                return _locked_result(path, keep_days, cutoff, candidates, dry_run, vacuum)
            if vacuum:
                vacuumed = _compact(conn)
        return {
            "ok": True,
            "db_path": str(path),
            "keep_days": keep_days,
            "cutoff": cutoff,
            "candidates": candidates,
            "deleted": deleted,
            "dry_run": dry_run,
            "vacuum": vacuum,
            "vacuumed": vacuumed,
        }
    finally:
        conn.close()
