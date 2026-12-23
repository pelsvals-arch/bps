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
    conn.execute("PRAGMA foreign_keys = ON")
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
            cursor = conn.execute(
                "DELETE FROM odds_snapshots WHERE julianday(observed_at) < julianday(?)",
                (cutoff,),
            )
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


def _delete_where(conn: sqlite3.Connection, table: str, where: str, params: tuple[Any, ...]) -> int:
    for attempt in range(1, _RETRY_ATTEMPTS + 1):
        try:
            cursor = conn.execute(f"DELETE FROM {table} WHERE {where}", params)
            conn.commit()
            return max(0, int(cursor.rowcount))
        except sqlite3.OperationalError as exc:
            conn.rollback()
            if not _is_busy_error(exc) or attempt == _RETRY_ATTEMPTS:
                raise
            time.sleep(_RETRY_DELAY_SECONDS * attempt)
    return 0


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
                conn,
                "SELECT COUNT(*) FROM odds_snapshots WHERE julianday(observed_at) < julianday(?)",
                (cutoff,),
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


def prune_prediction_artifacts(
    db_path: str | Path,
    *,
    keep_days: int = 90,
    dry_run: bool = False,
    vacuum: bool = False,
) -> dict[str, Any]:
    """Prune old prediction outcomes/score distributions/pipeline runs."""
    if keep_days < 1:
        return {"ok": False, "error": "keep_days_must_be_positive"}
    path = Path(db_path)
    if not path.exists():
        return {"ok": False, "error": "db_not_found", "db_path": str(path)}
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat(
        timespec="microseconds"
    )
    conn = _connect(path)
    report: dict[str, Any] = {
        "ok": True,
        "db_path": str(path),
        "keep_days": keep_days,
        "cutoff": cutoff,
        "dry_run": dry_run,
        "vacuum": vacuum,
        "candidates": {},
        "deleted": {},
    }
    try:
        queries = {
            "prediction_outcomes": (
                "SELECT COUNT(*) FROM prediction_outcomes WHERE julianday(settled_at) < julianday(?)",
                "julianday(settled_at) < julianday(?)",
            ),
            "score_distributions": (
                "SELECT COUNT(*) FROM score_distributions WHERE julianday(observed_at) < julianday(?)",
                "julianday(observed_at) < julianday(?)",
            ),
            "pipeline_runs": (
                "SELECT COUNT(*) FROM pipeline_runs WHERE julianday(started_at) < julianday(?)",
                "julianday(started_at) < julianday(?)",
            ),
            "event_observations": (
                "SELECT COUNT(*) FROM event_observations WHERE julianday(observed_at) < julianday(?)",
                "julianday(observed_at) < julianday(?)",
            ),
        }
        for table, (count_sql, where) in queries.items():
            try:
                row = _execute_busy_retry(conn, count_sql, (cutoff,)).fetchone()
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc).lower():
                    report["candidates"][table] = 0
                    report["deleted"][table] = 0
                    continue
                if _is_busy_error(exc):
                    report.update({"ok": False, "error": "database_locked"})
                    return report
                raise
            n = int(row[0] if row else 0)
            report["candidates"][table] = n
            if dry_run or n == 0:
                report["deleted"][table] = 0
                continue
            try:
                report["deleted"][table] = _delete_where(conn, table, where, (cutoff,))
            except sqlite3.OperationalError as exc:
                if _is_busy_error(exc):
                    report.update({"ok": False, "error": "database_locked"})
                    return report
                raise
        report["vacuumed"] = _compact(conn) if (not dry_run and vacuum) else False
        return report
    finally:
        conn.close()


def normalize_timestamps(db_path: str | Path, *, dry_run: bool = False) -> dict[str, Any]:
    """Normalize ISO timestamps in known columns to UTC microseconds +00:00."""
    path = Path(db_path)
    if not path.exists():
        return {"ok": False, "error": "db_not_found", "db_path": str(path)}
    targets = {
        "odds_snapshots": ["observed_at"],
        "canonical_events": ["start_at", "market_close_at"],
        "events": ["start_at", "market_close_at", "created_at"],
        "predictions": [
            "observed_at",
            "decision_observed_at",
            "event_start_at",
            "created_at",
            "settled_at",
            "market_observed_at",
        ],
        "prediction_outcomes": ["settled_at"],
        "model_runs": ["created_at"],
        "adapter_health": ["last_success"],
        "pipeline_runs": ["started_at", "finished_at"],
        "event_observations": ["observed_at"],
        "score_distributions": ["observed_at"],
        "closing_lines": ["captured_at"],
        "closing_lines_book": ["captured_at"],
        "bets": ["placed_at", "settled_at"],
        "results": ["created_at"],
        "tournaments": ["updated_at"],
        "bankroll": ["updated_at"],
    }
    conn = _connect(path)
    report: dict[str, Any] = {"ok": True, "db_path": str(path), "dry_run": dry_run, "updated": {}}
    try:
        from betdash.db.repository import _to_iso

        for table, cols in targets.items():
            try:
                existing = {
                    str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
                }
            except sqlite3.OperationalError:
                continue
            for col in cols:
                if col not in existing:
                    continue
                rows = conn.execute(
                    f"SELECT rowid, {col} FROM {table} WHERE {col} IS NOT NULL AND TRIM({col}) <> ''"
                ).fetchall()
                changed = 0
                for rowid, value in rows:
                    text = str(value)
                    norm = _to_iso(text)
                    if not norm or norm == text:
                        continue
                    changed += 1
                    if not dry_run:
                        conn.execute(f"UPDATE {table} SET {col} = ? WHERE rowid = ?", (norm, rowid))
                if changed:
                    report["updated"][f"{table}.{col}"] = changed
        if not dry_run:
            conn.commit()
        return report
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def cleanup_orphans(db_path: str | Path, *, dry_run: bool = False) -> dict[str, Any]:
    """Remove orphaned rows that have no parent in the current schema."""
    path = Path(db_path)
    if not path.exists():
        return {"ok": False, "error": "db_not_found", "db_path": str(path)}
    conn = _connect(path)
    report: dict[str, Any] = {"ok": True, "db_path": str(path), "dry_run": dry_run, "deleted": {}}
    stmts: list[tuple[str, str, str]] = [
        (
            "prediction_outcomes.missing_prediction",
            "prediction_outcomes",
            "prediction_id NOT IN (SELECT prediction_id FROM predictions WHERE prediction_id IS NOT NULL)",
        ),
        (
            "prediction_result_links.missing_prediction",
            "prediction_result_links",
            "prediction_event_uid NOT IN (SELECT event_uid FROM predictions)",
        ),
        (
            "prediction_result_links.missing_result",
            "prediction_result_links",
            "result_event_uid NOT IN (SELECT event_uid FROM results)",
        ),
        (
            "score_distributions.missing_run",
            "score_distributions",
            "model_run_id NOT IN (SELECT run_id FROM model_runs)",
        ),
        (
            "event_observations.missing_event",
            "event_observations",
            "event_uid NOT IN (SELECT event_uid FROM events) AND event_uid NOT IN (SELECT event_uid FROM canonical_events)",
        ),
        (
            "closing_lines.missing_event",
            "closing_lines",
            "event_uid NOT IN (SELECT event_uid FROM canonical_events) AND event_uid NOT IN (SELECT event_uid FROM events)",
        ),
        (
            "closing_lines_book.missing_event",
            "closing_lines_book",
            "event_uid NOT IN (SELECT event_uid FROM canonical_events) AND event_uid NOT IN (SELECT event_uid FROM events)",
        ),
        (
            "bets.missing_event",
            "bets",
            "event_uid NOT IN (SELECT event_uid FROM canonical_events) AND event_uid NOT IN (SELECT event_uid FROM events)",
        ),
        (
            "results.missing_event",
            "results",
            "event_uid NOT IN (SELECT event_uid FROM canonical_events) AND event_uid NOT IN (SELECT event_uid FROM events)",
        ),
    ]
    report_only: list[tuple[str, str, str]] = [
        (
            "odds_snapshots.missing_event_ref",
            "odds_snapshots",
            "event_uid NOT IN (SELECT event_uid FROM canonical_events) AND event_uid NOT IN (SELECT event_uid FROM events)",
        ),
        (
            "events.missing_canonical",
            "events",
            "event_uid NOT IN (SELECT event_uid FROM canonical_events)",
        ),
        (
            "predictions.unsettled_with_outcome_row",
            "predictions",
            "prediction_id IN (SELECT prediction_id FROM prediction_outcomes) AND actual_outcome IS NULL",
        ),
    ]
    try:
        for key, table, where in stmts:
            try:
                row = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc).lower():
                    report["deleted"][key] = 0
                    continue
                raise
            n = int(row[0] if row else 0)
            report["deleted"][key] = n
            if n and not dry_run:
                _delete_where(conn, table, where, ())
        report["orphans"] = {}
        for key, table, where in report_only:
            try:
                row = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc).lower():
                    report["orphans"][key] = 0
                    continue
                raise
            report["orphans"][key] = int(row[0] if row else 0)
        # also normalize missing settled_at for settled predictions where outcome exists
        try:
            row3 = conn.execute(
                """
                SELECT COUNT(*) FROM predictions
                WHERE model_run_id IS NOT NULL AND model_run_id NOT IN (SELECT run_id FROM model_runs)
                """
            ).fetchone()
            missing_run_n = int(row3[0] if row3 else 0)

            row = conn.execute(
                """
                SELECT COUNT(*) FROM predictions p
                JOIN prediction_outcomes o ON o.prediction_id = p.prediction_id
                WHERE p.actual_outcome IS NOT NULL AND p.settled_at IS NULL
                """
            ).fetchone()
            n = int(row[0] if row else 0)
            updated = {
                "predictions.settled_at_from_outcomes": n,
                "predictions.missing_run_set_null": missing_run_n,
            }
            if n and not dry_run:
                conn.execute(
                    """
                    UPDATE predictions
                    SET settled_at = (SELECT o.settled_at FROM prediction_outcomes o WHERE o.prediction_id = predictions.prediction_id)
                    WHERE actual_outcome IS NOT NULL AND settled_at IS NULL
                      AND EXISTS (SELECT 1 FROM prediction_outcomes o WHERE o.prediction_id = predictions.prediction_id)
                    """
                )
                conn.commit()

            row2 = conn.execute(
                """
                SELECT COUNT(*) FROM predictions
                WHERE actual_outcome IS NOT NULL
                  AND prediction_id NOT IN (SELECT prediction_id FROM prediction_outcomes)
                """
            ).fetchone()
            n2 = int(row2[0] if row2 else 0)
            updated["predictions.settled_missing_outcome_cleared"] = n2
            if n2 and not dry_run:
                conn.execute(
                    """
                    UPDATE predictions
                    SET actual_outcome=NULL, settled_at=NULL
                    WHERE actual_outcome IS NOT NULL
                      AND prediction_id NOT IN (SELECT prediction_id FROM prediction_outcomes)
                    """
                )
                conn.commit()

            if missing_run_n and not dry_run:
                conn.execute(
                    """
                    UPDATE predictions SET model_run_id=NULL
                    WHERE model_run_id IS NOT NULL AND model_run_id NOT IN (SELECT run_id FROM model_runs)
                    """
                )
                conn.commit()
            report["updated"] = updated
        except sqlite3.OperationalError:
            report.setdefault("updated", {})
        return report
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


_REDUNDANT_SNAPSHOT_INDEXES = (
    "idx_odds_snapshots_upsert_key",
    "idx_odds_snapshots_adapter_version",
    "idx_odds_snapshots_unique_key",
)

_USABLE_SNAPSHOT_INDEXES = (
    "idx_odds_snapshots_event_uid",
    "idx_odds_snapshots_observed_at",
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
            has_auto_unique = False
            try:
                has_auto_unique = any(
                    str(r[1]).startswith("sqlite_autoindex_odds_snapshots") and int(r[2]) == 1
                    for r in conn.execute("PRAGMA index_list(odds_snapshots)").fetchall()
                )
            except sqlite3.OperationalError:
                has_auto_unique = False
            for name in _REDUNDANT_SNAPSHOT_INDEXES:
                # Never drop the only UNIQUE index on legacy tables that still
                # rely on the explicit index for conflict detection.
                if name == "idx_odds_snapshots_unique_key" and not has_auto_unique:
                    continue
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


def rebuild_db(
    source_db_path: str | Path,
    output_db_path: str | Path,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Rebuild a snapshot into a new FK-enforced SQLite DB.

    This does not modify the source DB. It copies rows table-by-table into a
    fresh schema, normalizing timestamps and skipping rows that violate FK
    constraints in the target schema.
    """
    src = Path(source_db_path)
    out = Path(output_db_path)
    if not src.exists():
        return {"ok": False, "error": "db_not_found", "db_path": str(src)}
    if out.exists():
        if not overwrite:
            return {"ok": False, "error": "output_exists", "output": str(out)}
        out.unlink()
    out.parent.mkdir(parents=True, exist_ok=True)

    from betdash.db.repository import _to_iso

    schema_path = Path(__file__).with_name("schema_rebuild.sql")
    if not schema_path.exists():
        schema_path = Path(__file__).with_name("schema.sql")
    schema = schema_path.read_text(encoding="utf-8")
    src_conn = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    src_conn.row_factory = sqlite3.Row
    dst_conn = sqlite3.connect(out, timeout=30)
    dst_conn.row_factory = sqlite3.Row
    dst_conn.execute("PRAGMA busy_timeout = 30000")
    dst_conn.execute("PRAGMA journal_mode = WAL")
    dst_conn.execute("PRAGMA synchronous = NORMAL")
    report: dict[str, Any] = {
        "ok": True,
        "source": str(src),
        "output": str(out),
        "copied": {},
        "skipped_fk": {},
        "normalized_columns": {},
        "sanitized": {},
    }
    try:
        dst_conn.executescript(schema)
        # Preserve any source tables not present in rebuild schema (lossless rebuild).
        src_master = src_conn.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 WHEN 'trigger' THEN 2 WHEN 'view' THEN 3 ELSE 4 END, name"
        ).fetchall()
        existing = {
            str(r[0])
            for r in dst_conn.execute(
                "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        for typ, name, sql in src_master:
            if str(name) in existing:
                continue
            if str(typ) not in {"table", "index", "trigger", "view"}:
                continue
            try:
                dst_conn.execute(str(sql))
                existing.add(str(name))
            except sqlite3.OperationalError:
                # Best-effort: unknown/unsupported object should not fail whole rebuild.
                report.setdefault("schema_copy_skipped", []).append(str(name))
        dst_conn.commit()
        dst_conn.execute("PRAGMA foreign_keys = OFF")

        tables = [
            r[0]
            for r in src_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        preferred = [
            "events",
            "canonical_events",
            "participants",
            "event_aliases",
            "market_types",
            "model_runs",
            "odds_snapshots",
            "results",
            "feature_values",
            "predictions",
            "prediction_outcomes",
            "prediction_result_links",
            "score_distributions",
            "closing_lines",
            "closing_lines_book",
            "bets",
            "bankroll",
            "tournaments",
            "adapter_health",
            "pipeline_runs",
            "event_observations",
            "event_source_map",
            "sackmann_matches",
        ]
        ordered = [t for t in preferred if t in tables] + [t for t in tables if t not in preferred]

        ts_cols = {
            "odds_snapshots": {"observed_at"},
            "canonical_events": {"start_at", "market_close_at"},
            "events": {"start_at", "market_close_at", "created_at"},
            "predictions": {
                "observed_at",
                "decision_observed_at",
                "event_start_at",
                "created_at",
                "settled_at",
                "market_observed_at",
            },
            "prediction_outcomes": {"settled_at"},
            "model_runs": {"created_at"},
            "adapter_health": {"last_success"},
            "pipeline_runs": {"started_at", "finished_at"},
            "event_observations": {"observed_at"},
            "score_distributions": {"observed_at"},
            "closing_lines": {"captured_at"},
            "closing_lines_book": {"captured_at"},
            "bets": {"placed_at", "settled_at"},
            "results": {"created_at"},
            "tournaments": {"updated_at"},
            "bankroll": {"updated_at"},
            "event_source_map": {"created_at"},
        }

        for table in ordered:
            src_cols = [
                str(r[1]) for r in src_conn.execute(f"PRAGMA table_info({table})").fetchall()
            ]
            dst_cols = [
                str(r[1]) for r in dst_conn.execute(f"PRAGMA table_info({table})").fetchall()
            ]
            cols = [c for c in src_cols if c in dst_cols]
            if not cols:
                continue
            placeholders = ", ".join(["?"] * len(cols))
            col_list = ", ".join(cols)
            verb = "INSERT OR REPLACE" if table == "bankroll" else "INSERT OR IGNORE"
            insert_sql = f"{verb} INTO {table} ({col_list}) VALUES ({placeholders})"
            select_sql = f"SELECT {col_list} FROM {table}"
            rows = src_conn.execute(select_sql)
            copied = 0
            skipped = 0
            normalized = 0
            tcols = ts_cols.get(table, set())
            batch: list[tuple[Any, ...]] = []
            batch_size = 5000
            for row in rows:
                values = list(row)
                for i, col in enumerate(cols):
                    if col in tcols and values[i] is not None:
                        nv = _to_iso(values[i])
                        if nv != values[i]:
                            values[i] = nv
                            normalized += 1
                batch.append(tuple(values))
                if len(batch) >= batch_size:
                    before = dst_conn.total_changes
                    dst_conn.executemany(insert_sql, batch)
                    copied += max(0, dst_conn.total_changes - before)
                    skipped += len(batch) - max(0, dst_conn.total_changes - before)
                    batch.clear()
            if batch:
                before = dst_conn.total_changes
                dst_conn.executemany(insert_sql, batch)
                copied += max(0, dst_conn.total_changes - before)
                skipped += len(batch) - max(0, dst_conn.total_changes - before)
            dst_conn.commit()
            report["copied"][table] = copied
            if skipped:
                report["skipped_fk"][table] = skipped
            if normalized:
                report["normalized_columns"][table] = normalized

        # Sanitize known broken refs before FK check.
        sanitizers = [
            (
                "predictions.missing_run_set_null",
                "UPDATE predictions SET model_run_id=NULL WHERE model_run_id IS NOT NULL AND model_run_id NOT IN (SELECT run_id FROM model_runs)",
            ),
            (
                "predictions.settled_missing_outcome_cleared",
                "UPDATE predictions SET actual_outcome=NULL, settled_at=NULL WHERE actual_outcome IS NOT NULL AND prediction_id NOT IN (SELECT prediction_id FROM prediction_outcomes)",
            ),
            (
                "prediction_outcomes.missing_prediction_deleted",
                "DELETE FROM prediction_outcomes WHERE prediction_id NOT IN (SELECT prediction_id FROM predictions WHERE prediction_id IS NOT NULL)",
            ),
            (
                "score_distributions.missing_run_deleted",
                "DELETE FROM score_distributions WHERE model_run_id NOT IN (SELECT run_id FROM model_runs)",
            ),
            (
                "prediction_result_links.missing_prediction_deleted",
                "DELETE FROM prediction_result_links WHERE prediction_event_uid NOT IN (SELECT event_uid FROM predictions)",
            ),
            (
                "prediction_result_links.missing_result_deleted",
                "DELETE FROM prediction_result_links WHERE result_event_uid NOT IN (SELECT event_uid FROM results)",
            ),
            (
                "predictions.outcome_backfilled_from_outcomes",
                "UPDATE predictions SET actual_outcome=(SELECT o.actual FROM prediction_outcomes o WHERE o.prediction_id=predictions.prediction_id), settled_at=COALESCE(settled_at,(SELECT o.settled_at FROM prediction_outcomes o WHERE o.prediction_id=predictions.prediction_id)) WHERE actual_outcome IS NULL AND prediction_id IN (SELECT prediction_id FROM prediction_outcomes)",
            ),
            (
                "event_observations.missing_event_deleted",
                "DELETE FROM event_observations WHERE event_uid NOT IN (SELECT event_uid FROM events) AND event_uid NOT IN (SELECT event_uid FROM canonical_events)",
            ),
        ]
        for key, sql in sanitizers:
            try:
                cur = dst_conn.execute(sql)
                report["sanitized"][key] = max(0, int(cur.rowcount))
                dst_conn.commit()
            except sqlite3.OperationalError:
                report["sanitized"][key] = None

        dst_conn.execute("PRAGMA foreign_keys = ON")
        fk = dst_conn.execute("PRAGMA foreign_key_check").fetchall()
        report["foreign_key_violations"] = len(fk)
        if fk:
            report["foreign_key_violations_sample"] = [list(r)[:4] for r in fk[:20]]
        try:
            dst_conn.execute("ANALYZE")
            dst_conn.execute("PRAGMA optimize")
            dst_conn.commit()
        except sqlite3.OperationalError:
            pass
        integ = dst_conn.execute("PRAGMA integrity_check").fetchone()
        report["integrity_check"] = integ[0] if integ else None
        report["orphan_summary"] = {}
        checks = {
            "predictions.missing_run": "SELECT COUNT(*) FROM predictions WHERE model_run_id IS NOT NULL AND model_run_id NOT IN (SELECT run_id FROM model_runs)",
            "predictions.settled_missing_outcome": "SELECT COUNT(*) FROM predictions WHERE actual_outcome IS NOT NULL AND prediction_id NOT IN (SELECT prediction_id FROM prediction_outcomes)",
            "odds_snapshots.missing_event_ref": "SELECT COUNT(*) FROM odds_snapshots WHERE event_uid NOT IN (SELECT event_uid FROM canonical_events) AND event_uid NOT IN (SELECT event_uid FROM events)",
            "predictions.unsettled_with_outcome_row": "SELECT COUNT(*) FROM predictions p JOIN prediction_outcomes o ON o.prediction_id=p.prediction_id WHERE p.actual_outcome IS NULL",
        }
        for k, q in checks.items():
            try:
                report["orphan_summary"][k] = int(dst_conn.execute(q).fetchone()[0])
            except Exception:
                report["orphan_summary"][k] = None
        try:
            report["output_bytes"] = out.stat().st_size
            report["source_bytes"] = src.stat().st_size
        except OSError:
            pass
        return report
    except Exception:
        dst_conn.rollback()
        raise
    finally:
        src_conn.close()
        dst_conn.close()


def audit_db(db_path: str | Path) -> dict[str, Any]:
    """Read-only health audit for a SQLite DB (no mutations)."""
    path = Path(db_path)
    if not path.exists():
        return {"ok": False, "error": "db_not_found", "db_path": str(path)}

    uri = f"{path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    report: dict[str, Any] = {
        "ok": True,
        "db_path": str(path),
        "bytes": path.stat().st_size,
    }
    try:
        report["journal_mode"] = conn.execute("PRAGMA journal_mode").fetchone()[0]
        report["page_count"] = int(conn.execute("PRAGMA page_count").fetchone()[0])
        report["freelist_count"] = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
        report["page_size"] = int(conn.execute("PRAGMA page_size").fetchone()[0])
        report["integrity_check"] = conn.execute("PRAGMA integrity_check").fetchone()[0]
        try:
            report["foreign_key_violations"] = len(
                conn.execute("PRAGMA foreign_key_check").fetchall()
            )
        except sqlite3.OperationalError:
            report["foreign_key_violations"] = None

        tables = [
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        report["tables"] = tables

        counts: dict[str, int] = {}
        for t in (
            "odds_snapshots",
            "canonical_events",
            "events",
            "predictions",
            "prediction_outcomes",
            "results",
            "model_runs",
            "score_distributions",
            "event_observations",
        ):
            if t in tables:
                try:
                    counts[t] = int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
                except sqlite3.OperationalError:
                    pass
        report["row_counts"] = counts

        # Same grouping the `dedup-events` merge uses, so freshness of the
        # duplicate backlog is visible without running a separate command.
        try:
            from betdash.db.canonical_dedup import groups as duplicate_groups

            duplicates = duplicate_groups(conn)
            report["duplicate_event_groups"] = len(duplicates)
            report["duplicate_event_conflicts"] = sum(
                1 for group in duplicates if group.get("conflicting_results")
            )
        except sqlite3.Error:
            report["duplicate_event_groups"] = None
            report["duplicate_event_conflicts"] = None

        # Timestamp drift (same targets as normalize_timestamps, but count only).
        targets = {
            "odds_snapshots": ["observed_at"],
            "canonical_events": ["start_at", "market_close_at"],
            "events": ["start_at", "market_close_at", "created_at"],
            "predictions": [
                "observed_at",
                "decision_observed_at",
                "event_start_at",
                "created_at",
                "settled_at",
                "market_observed_at",
            ],
            "prediction_outcomes": ["settled_at"],
            "model_runs": ["created_at"],
            "adapter_health": ["last_success"],
            "pipeline_runs": ["started_at", "finished_at"],
            "event_observations": ["observed_at"],
            "score_distributions": ["observed_at"],
            "closing_lines": ["captured_at"],
            "closing_lines_book": ["captured_at"],
            "bets": ["placed_at", "settled_at"],
            "results": ["created_at"],
            "tournaments": ["updated_at"],
            "bankroll": ["updated_at"],
        }
        drift: dict[str, int] = {}
        for table, cols in targets.items():
            if table not in tables:
                continue
            existing = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for col in cols:
                if col not in existing:
                    continue
                try:
                    row = conn.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE {col} IS NOT NULL AND TRIM({col}) <> '' AND {col} NOT LIKE '%+00:00'"
                    ).fetchone()
                    n = int(row[0] if row else 0)
                    if n:
                        drift[f"{table}.{col}"] = n
                except sqlite3.OperationalError:
                    continue
        report["timestamp_drift"] = drift

        # Orphans/report-only checks.
        orphan_checks = {
            "prediction_outcomes.missing_prediction": "SELECT COUNT(*) FROM prediction_outcomes WHERE prediction_id NOT IN (SELECT prediction_id FROM predictions WHERE prediction_id IS NOT NULL)",
            "prediction_result_links.missing_prediction": "SELECT COUNT(*) FROM prediction_result_links WHERE prediction_event_uid NOT IN (SELECT event_uid FROM predictions)",
            "prediction_result_links.missing_result": "SELECT COUNT(*) FROM prediction_result_links WHERE result_event_uid NOT IN (SELECT event_uid FROM results)",
            "score_distributions.missing_run": "SELECT COUNT(*) FROM score_distributions WHERE model_run_id NOT IN (SELECT run_id FROM model_runs)",
            "predictions.missing_run": "SELECT COUNT(*) FROM predictions WHERE model_run_id IS NOT NULL AND model_run_id NOT IN (SELECT run_id FROM model_runs)",
            "predictions.settled_missing_outcome": "SELECT COUNT(*) FROM predictions WHERE actual_outcome IS NOT NULL AND prediction_id NOT IN (SELECT prediction_id FROM prediction_outcomes)",
            "predictions.unsettled_with_outcome_row": "SELECT COUNT(*) FROM predictions p JOIN prediction_outcomes o ON o.prediction_id=p.prediction_id WHERE p.actual_outcome IS NULL",
            "event_observations.missing_event": "SELECT COUNT(*) FROM event_observations WHERE event_uid NOT IN (SELECT event_uid FROM events) AND event_uid NOT IN (SELECT event_uid FROM canonical_events)",
            "odds_snapshots.missing_event_ref": "SELECT COUNT(*) FROM odds_snapshots WHERE event_uid NOT IN (SELECT event_uid FROM canonical_events) AND event_uid NOT IN (SELECT event_uid FROM events)",
        }
        orphans: dict[str, int] = {}
        for key, sql in orphan_checks.items():
            table = key.split(".", 1)[0]
            if table not in tables:
                continue
            try:
                orphans[key] = int(conn.execute(sql).fetchone()[0])
            except sqlite3.OperationalError:
                continue
        report["orphans"] = orphans

        # Redundant indexes.
        redundant_present: dict[str, list[str]] = {}
        for table in tables:
            try:
                names = sorted(_index_names(conn, table))
            except sqlite3.OperationalError:
                continue
            present = [
                n
                for n in names
                if n in set(_REDUNDANT_SNAPSHOT_INDEXES)
                or n
                in {"idx_score_distributions_event", "idx_closing_event", "idx_closing_book_event"}
            ]
            if present:
                redundant_present[table] = present
        report["redundant_indexes"] = redundant_present

        # dbstat hotspots (optional).
        hotspots: list[dict[str, Any]] = []
        try:
            rows = conn.execute(
                """
                SELECT name, SUM(pgsize) AS bytes
                FROM dbstat
                WHERE name NOT LIKE 'sqlite_%'
                GROUP BY name
                ORDER BY bytes DESC
                LIMIT 15
                """
            ).fetchall()
            hotspots = [{"name": str(r[0]), "bytes": int(r[1] or 0)} for r in rows]
        except sqlite3.OperationalError:
            hotspots = []
        report["hotspots"] = hotspots
        return report
    finally:
        conn.close()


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
