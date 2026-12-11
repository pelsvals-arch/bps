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


_REDUNDANT_SNAPSHOT_INDEXES = (
    "idx_odds_snapshots_upsert_key",
    "idx_odds_snapshots_adapter_version",
)

_SERIES_PARTITION = "PARTITION BY event_uid, bookmaker, market, outcome, line_key, adapter_version"


def _repeat_predicate(placeholders: str) -> str:
    # Keep the first and the last row of every unchanged run. Dropping the run's
    # newest row would hide a price that never moved from windows that start
    # later (e.g. closing lines look 24h back, 68h back would be lost).
    return f"""
        SELECT id FROM (
            SELECT id, odds_decimal, LAG(odds_decimal) OVER (
                {_SERIES_PARTITION} ORDER BY observed_at, id
            ) AS prev, LEAD(odds_decimal) OVER (
                {_SERIES_PARTITION} ORDER BY observed_at, id
            ) AS following
            FROM odds_snapshots
            WHERE is_live = 0 AND event_uid IN ({placeholders})
        ) WHERE prev IS NOT NULL AND odds_decimal = prev
          AND following IS NOT NULL AND odds_decimal = following
    """


def _index_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA index_list({table})")}


def compact_snapshots(
    db_path: str | Path,
    *,
    dry_run: bool = True,
    vacuum: bool = False,
    batch: int = 50,
) -> dict[str, Any]:
    """Collapse repeated, unchanged prices in ``odds_snapshots``.

    A price that is re-stored on every poll adds no information: the same
    ``odds_decimal`` for the same event/book/market/outcome/line/adapter is
    repeated until it changes. Keeping only the first row of each run leaves
    every consumer (closing lines, features, backtests) reading the same
    numbers with a fraction of the rows.

    Live snapshots are left untouched, and rows are processed event by event so
    the write transaction stays short and memory stays flat.
    """
    if batch < 1:
        return {"ok": False, "error": "batch_must_be_positive"}
    path = Path(db_path)
    if not path.exists():
        return {"ok": False, "error": "db_not_found", "db_path": str(path)}
    conn = _connect(path)
    candidates = 0
    deleted = 0
    indexes_dropped = 0
    vacuumed = False
    try:
        try:
            events = [
                str(row[0])
                for row in conn.execute(
                    "SELECT DISTINCT event_uid FROM odds_snapshots WHERE is_live = 0 "
                    "ORDER BY event_uid"
                ).fetchall()
            ]
        except sqlite3.OperationalError as exc:
            if not _is_busy_error(exc):
                raise
            return {"ok": False, "error": "database_locked", "db_path": str(path)}
        for start in range(0, len(events), batch):
            chunk = events[start : start + batch]
            placeholders = ",".join("?" for _ in chunk)
            try:
                row = conn.execute(
                    f"SELECT COUNT(*) FROM ({_repeat_predicate(placeholders)})", chunk
                ).fetchone()
                candidates += int(row[0] if row else 0)
                if dry_run:
                    continue
                before = conn.total_changes
                conn.execute(
                    f"DELETE FROM odds_snapshots WHERE id IN ({_repeat_predicate(placeholders)})",
                    chunk,
                )
                conn.commit()
                deleted += conn.total_changes - before
            except sqlite3.OperationalError as exc:
                conn.rollback()
                if not _is_busy_error(exc):
                    raise
                return {
                    "ok": False,
                    "error": "database_locked",
                    "db_path": str(path),
                    "candidates": candidates,
                    "deleted": deleted,
                    "dry_run": dry_run,
                }
        if not dry_run:
            before_names = _index_names(conn, "odds_snapshots")
            for name in _REDUNDANT_SNAPSHOT_INDEXES:
                if name in before_names:
                    conn.execute(f"DROP INDEX IF EXISTS {name}")
                    indexes_dropped += 1
            conn.commit()
            if vacuum:
                vacuumed = _compact(conn)
        remaining = int(conn.execute("SELECT COUNT(*) FROM odds_snapshots").fetchone()[0])
        return {
            "ok": True,
            "db_path": str(path),
            "dry_run": dry_run,
            "candidates": candidates,
            "deleted": deleted,
            "remaining": remaining,
            "indexes_dropped": indexes_dropped,
            "vacuum": vacuum,
            "vacuumed": vacuumed,
        }
    finally:
        conn.close()


def _sackmann_date(value: Any) -> str | None:
    """Return a YYYYMMDD string when the stored tourney date parses."""
    text = str(value or "").strip()
    if len(text) != 8 or not text.isdigit():
        return None
    try:
        datetime.strptime(text, "%Y%m%d")
    except ValueError:
        return None
    return text


def prune_inactive_players(
    db_path: str | Path,
    inactive_days: int = 540,
    dry_run: bool = False,
    vacuum: bool = False,
) -> dict[str, Any]:
    """Delete Sackmann matches where both players have stopped playing.

    A match only matters for future forecasts through its players: it feeds
    their Elo/form history and can be replayed as a head-to-head example. When
    neither player has appeared for ``inactive_days`` before the newest stored
    date, keeping the row only costs feature-build time, so it is dropped.
    Matches with at least one recently active player are always kept, which
    preserves the rating path of everybody who can still be predicted.
    """
    if inactive_days < 1:
        return {"ok": False, "error": "inactive_days_must_be_positive"}
    path = Path(db_path)
    if not path.exists():
        return {"ok": False, "error": "db_not_found", "db_path": str(path)}
    conn = _connect(path)
    try:
        rows = _execute_busy_retry(
            conn,
            "SELECT tourney_date, winner_name, loser_name FROM sackmann_matches",
        ).fetchall()
        last_seen: dict[str, str] = {}
        dates: list[str] = []
        for raw_date, winner, loser in rows:
            day = _sackmann_date(raw_date)
            if day is None:
                continue
            dates.append(day)
            for name in (winner, loser):
                key = str(name or "").strip()
                if not key:
                    continue
                if day > last_seen.get(key, ""):
                    last_seen[key] = day
        if not dates:
            return {
                "ok": True,
                "db_path": str(path),
                "inactive_days": inactive_days,
                "reference_date": None,
                "cutoff_date": None,
                "candidates": 0,
                "deleted": 0,
                "players_removed": 0,
                "dry_run": dry_run,
                "vacuum": vacuum,
                "vacuumed": False,
            }
        reference = max(dates)
        cutoff = (datetime.strptime(reference, "%Y%m%d") - timedelta(days=inactive_days)).strftime(
            "%Y%m%d"
        )
        stale = {name for name, day in last_seen.items() if day < cutoff}
        doomed = [
            (str(raw_date), str(winner or "").strip(), str(loser or "").strip())
            for raw_date, winner, loser in rows
            if _sackmann_date(raw_date) is not None
            and str(winner or "").strip() in stale
            and str(loser or "").strip() in stale
        ]
        deleted = 0
        removed_players = 0
        vacuumed = False
        if not dry_run and doomed:
            try:
                before = conn.total_changes
                conn.executemany(
                    "DELETE FROM sackmann_matches"
                    " WHERE tourney_date = ? AND winner_name = ? AND loser_name = ?",
                    doomed,
                )
                conn.commit()
                deleted = conn.total_changes - before
            except sqlite3.OperationalError as exc:
                conn.rollback()
                if not _is_busy_error(exc):
                    raise
                return {
                    "ok": False,
                    "error": "database_locked",
                    "db_path": str(path),
                    "inactive_days": inactive_days,
                    "reference_date": reference,
                    "cutoff_date": cutoff,
                    "candidates": len(doomed),
                    "deleted": 0,
                    "players_removed": 0,
                    "dry_run": dry_run,
                    "vacuum": vacuum,
                }
            try:
                remaining = {
                    str(name or "").strip()
                    for name in conn.execute(
                        "SELECT winner_name FROM sackmann_matches UNION"
                        " SELECT loser_name FROM sackmann_matches"
                    ).fetchall()
                    for name in name
                }
            except sqlite3.OperationalError:
                remaining = set()
            removed_players = len(stale - remaining)
            if vacuum:
                vacuumed = _compact(conn)
        return {
            "ok": True,
            "db_path": str(path),
            "inactive_days": inactive_days,
            "reference_date": reference,
            "cutoff_date": cutoff,
            "candidates": len(doomed),
            "deleted": deleted,
            "players_removed": removed_players,
            "dry_run": dry_run,
            "vacuum": vacuum,
            "vacuumed": vacuumed,
        }
    finally:
        conn.close()
