"""SQLite schema initialization and the append-only snapshot repository."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from betdash.normalize.models import CanonicalEvent

if TYPE_CHECKING:
    from betdash.results.ingest import ResultRow

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

ADAPTER_STALE_AFTER_SEC = 6 * 60 * 60


def _refresh_adapter_freshness(
    adapters: list[dict[str, Any]], now: datetime | None = None
) -> list[str]:
    """Recompute adapter freshness from last_success and flag stale sources.

    Stored ``freshness_sec`` is written at poll time and goes stale as soon as
    the adapter is not polled, so status must recompute it on every read.
    """
    current = now or datetime.now(UTC)
    stale: list[str] = []
    for adapter in adapters:
        last_success = adapter.get("last_success")
        if not last_success:
            continue
        try:
            timestamp = datetime.fromisoformat(str(last_success).replace("Z", "+00:00"))
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=UTC)
            age = (current - timestamp).total_seconds()
        except ValueError:
            continue
        adapter["freshness_sec"] = round(max(0.0, age), 3)
        adapter["stale"] = age > ADAPTER_STALE_AFTER_SEC
        if adapter["stale"]:
            stale.append(str(adapter.get("bookmaker")))
    return stale


def _encode_score_distribution(distribution: dict[Any, float]) -> dict[str, float]:
    """Encode ScoreAtom tuple keys as stable strings for JSON storage."""
    encoded: dict[str, float] = {}
    for key, value in distribution.items():
        if isinstance(key, tuple) and all(
            isinstance(part, tuple) and len(part) == 2 for part in key
        ):
            text = "|".join(f"{int(a)}-{int(b)}" for a, b in key)
        else:
            text = str(key)
        encoded[text] = float(value)
    return encoded


def _decode_score_distribution(distribution: dict[str, Any]) -> dict[Any, float]:
    """Restore tuple ScoreAtom keys when the stored key is a set-score string."""
    decoded: dict[Any, float] = {}
    for key, value in distribution.items():
        atom: Any = key
        parts = str(key).split("|")
        if parts and all(part.count("-") == 1 for part in parts):
            try:
                atom = tuple(
                    (int(part.split("-", 1)[0]), int(part.split("-", 1)[1])) for part in parts
                )
            except ValueError:
                atom = key
        decoded[atom] = float(value)
    return decoded


_INSERT_SNAPSHOT = """
INSERT INTO odds_snapshots (
    event_uid,
    bookmaker,
    market,
    outcome,
    line,
    line_key,
    odds_decimal,
    observed_at,
    source_event_id,
    source_url,
    adapter_version,
    is_live,
    payload_hash,
    market_version,
    correction_type,
    supersedes,
    run_id
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (event_uid, bookmaker, market, outcome, line_key, observed_at, adapter_version)
DO NOTHING
"""

_UPDATE_SNAPSHOT_OBSERVED = """
UPDATE OR IGNORE odds_snapshots
SET observed_at = ?, payload_hash = ?
WHERE id = ?
"""

_LATEST_SERIES_STATES = """
SELECT event_uid, id, bookmaker, market, outcome, line_key, adapter_version, odds_decimal
FROM (
    SELECT
        *,
        ROW_NUMBER() OVER (
            PARTITION BY event_uid, bookmaker, market, outcome, line_key, adapter_version
            ORDER BY observed_at DESC, id DESC
        ) AS row_number
    FROM odds_snapshots
    WHERE event_uid IN ({placeholders})
)
WHERE row_number = 1
"""


def _collapse_repeated_prices(
    connection: sqlite3.Connection, parameters: list[tuple]
) -> tuple[list[tuple], list[tuple]]:
    """Split insert parameters into real inserts and last-write-wins updates.

    A prematch snapshot whose price equals the latest stored price of the same
    series is not a new state: it only moves ``observed_at`` forward on the
    existing row. Keeping the row at the newest observation means windows
    counted back from the event start (closing lines) still see the price.
    Live rows and corrections are always inserted unchanged.
    """

    event_uids = sorted({str(row[0]) for row in parameters})
    placeholders = ", ".join("?" for _ in event_uids)
    latest: dict[tuple, tuple[int | None, float]] = {
        (str(row[0]), str(row[2]), str(row[3]), str(row[4]), row[5], str(row[6])): (
            int(row[1]),
            float(row[7]),
        )
        for row in connection.execute(
            _LATEST_SERIES_STATES.format(placeholders=placeholders), event_uids
        )
    }
    inserts: list[tuple] = []
    updates: list[tuple] = []
    pending: dict[tuple, int] = {}
    for row in parameters:
        if int(row[11]) or row[14] or row[15]:
            inserts.append(row)
            continue
        key = (str(row[0]), str(row[1]), str(row[2]), str(row[3]), row[5], str(row[10]))
        state = latest.get(key)
        if state is None:
            latest[key] = (None, float(row[6]))
            pending[key] = len(inserts)
            inserts.append(row)
        elif state[1] == float(row[6]):
            if state[0] is not None:
                updates.append((row[7], row[12], state[0]))
            elif key in pending:
                inserts[pending[key]] = row
        else:
            latest[key] = (None, float(row[6]))
            pending[key] = len(inserts)
            inserts.append(row)
    return inserts, updates


_LATEST_SNAPSHOTS = """
SELECT
    event_uid,
    bookmaker,
    market,
    outcome,
    line,
    odds_decimal,
    observed_at,
    source_event_id,
    source_url,
    adapter_version,
    is_live,
    payload_hash,
    market_version,
    correction_type,
    supersedes,
    run_id
FROM (
    SELECT
        *,
        ROW_NUMBER() OVER (
            PARTITION BY bookmaker, market, outcome, line_key
            ORDER BY observed_at DESC, id DESC
        ) AS row_number
    FROM odds_snapshots
    WHERE event_uid = ?
)
WHERE row_number = 1
ORDER BY bookmaker, market, outcome, line
"""

_LATEST_SNAPSHOTS_MANY = """
SELECT
    event_uid,
    bookmaker,
    market,
    outcome,
    line,
    odds_decimal,
    observed_at,
    source_event_id,
    source_url,
    adapter_version,
    is_live,
    payload_hash,
    market_version,
    correction_type,
    supersedes,
    run_id
FROM (
    SELECT
        *,
        ROW_NUMBER() OVER (
            PARTITION BY event_uid, bookmaker, market, outcome, line_key
            ORDER BY observed_at DESC, id DESC
        ) AS row_number
    FROM odds_snapshots
    WHERE event_uid IN (
        {placeholders}
    )
)
WHERE row_number = 1
ORDER BY event_uid, bookmaker, market, outcome, line
"""

_UPSERT_ADAPTER_HEALTH = """
INSERT INTO adapter_health (
    bookmaker,
    status,
    last_success,
    error_count,
    adapter_version,
    last_error,
    rows_last_poll,
    payload_hash,
    freshness_sec,
    rows_parsed,
    rows_dropped,
    parse_errors
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (bookmaker) DO UPDATE SET
    status = excluded.status,
    last_success = excluded.last_success,
    error_count = excluded.error_count,
    adapter_version = excluded.adapter_version,
    last_error = excluded.last_error,
    rows_last_poll = excluded.rows_last_poll,
    payload_hash = excluded.payload_hash,
    freshness_sec = excluded.freshness_sec,
    rows_parsed = excluded.rows_parsed,
    rows_dropped = excluded.rows_dropped,
    parse_errors = excluded.parse_errors
"""

_UPSERT_CANONICAL_EVENT = """
INSERT INTO canonical_events (
    event_uid,
    sport,
    league,
    participant_ids,
    start_at,
    mapping_confidence,
    market_close_at
) VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (event_uid) DO UPDATE SET
    sport = excluded.sport,
    league = excluded.league,
    participant_ids = excluded.participant_ids,
    start_at = excluded.start_at,
    mapping_confidence = excluded.mapping_confidence,
    market_close_at = COALESCE(excluded.market_close_at, canonical_events.market_close_at)
"""


@dataclass(frozen=True, slots=True)
class Snapshot:
    """One observed price. Stored rows are immutable."""

    event_uid: str
    bookmaker: str
    market: str
    outcome: str
    odds_decimal: float
    observed_at: datetime
    source_event_id: str
    adapter_version: str
    is_live: bool = False
    source_url: str | None = None
    line: float | None = None
    payload_hash: str | None = None
    market_version: str | None = None
    correction_type: str | None = None
    supersedes: int | None = None
    run_id: str | None = None


@dataclass(frozen=True, slots=True)
class AdapterHealth:
    """Last known state of a bookmaker adapter."""

    bookmaker: str
    status: str
    last_success: datetime | None
    error_count: int
    adapter_version: str
    last_error: str | None = None
    rows_last_poll: int | None = None
    payload_hash: str | None = None
    freshness_sec: float | None = None
    rows_parsed: int | None = None
    rows_dropped: int | None = None
    parse_errors: int | None = None


def _parse_dt(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
            else:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _to_iso(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        # Keep already-canonical UTC ISO strings byte-for-byte so repeated
        # normalization is a no-op and round-trips preserve the input.
        if "T" in text and text.endswith("+00:00"):
            return text
        dt = _parse_dt(text)
        if dt is None:
            # Preserve unparseable non-empty strings to avoid silent data loss.
            return text
        return dt.isoformat(timespec="microseconds")
    dt = _parse_dt(value)
    if dt is None:
        return str(value)
    return dt.isoformat(timespec="microseconds")


def _from_iso(value: str | None) -> datetime | None:
    return _parse_dt(value)


def init_db(path: str) -> None:
    """Create the database file and all tables, idempotently."""

    db_path = Path(path)
    if db_path.parent != Path("."):
        db_path.parent.mkdir(parents=True, exist_ok=True)

    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    connection = sqlite3.connect(str(db_path))
    try:
        connection.executescript(schema)
        connection.commit()
    finally:
        connection.close()


def _snapshot_from_row(row: sqlite3.Row) -> Snapshot:
    keys = set(row.keys())
    observed_at = _from_iso(row["observed_at"])
    if observed_at is None:
        raise ValueError(f"snapshot observed_at missing for event {row['event_uid']}")
    return Snapshot(
        event_uid=row["event_uid"],
        bookmaker=row["bookmaker"],
        market=row["market"],
        outcome=row["outcome"],
        odds_decimal=row["odds_decimal"],
        observed_at=observed_at,
        source_event_id=row["source_event_id"],
        adapter_version=row["adapter_version"],
        is_live=bool(row["is_live"]),
        source_url=row["source_url"],
        line=row["line"] if "line" in keys else None,
        payload_hash=row["payload_hash"] if "payload_hash" in keys else None,
        market_version=row["market_version"] if "market_version" in keys else None,
        correction_type=row["correction_type"] if "correction_type" in keys else None,
        supersedes=row["supersedes"] if "supersedes" in keys else None,
        run_id=row["run_id"] if "run_id" in keys else None,
    )


logger = logging.getLogger(__name__)



# Negative cache_size is KiB. 8 MiB covers hot-path point lookups without
# letting the pager retain a large working set inside the 4G worker cgroup.
# mmap_size=0 keeps the database out of the process address space (those
# pages count toward MemoryMax). temp_store=FILE keeps big sorts on disk.
_SQLITE_CACHE_KIB = 8192
# After a resetting checkpoint, keep the -wal file at most this big so its
# high-water mark does not stay in the cgroup page cache. Autocheckpoint
# fires around 4 MiB, so 8 MiB is one extra batch of headroom.
_SQLITE_WAL_BYTES = 8 * 1024 * 1024
# Passive checkpoint after this many WAL pages (~4 MiB at the default page size).
_SQLITE_WAL_AUTOCHECKPOINT_PAGES = 1000


def _apply_sqlite_memory_pragmas(connection: sqlite3.Connection) -> None:
    connection.execute(f"PRAGMA cache_size = -{_SQLITE_CACHE_KIB}")
    connection.execute("PRAGMA mmap_size = 0")
    connection.execute("PRAGMA temp_store = FILE")


def _apply_sqlite_wal_pragmas(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute(f"PRAGMA journal_size_limit = {_SQLITE_WAL_BYTES}")
    connection.execute(f"PRAGMA wal_autocheckpoint = {_SQLITE_WAL_AUTOCHECKPOINT_PAGES}")


    connection.execute(f"PRAGMA wal_autocheckpoint = {_SQLITE_WAL_AUTOCHECKPOINT_PAGES}")


_WAL_CHECKPOINT_MODES = ("PASSIVE", "FULL", "RESTART", "TRUNCATE")


def checkpoint_wal(
    path: str | Path, *, mode: str = "PASSIVE"
) -> tuple[int, int, int] | None:
    """Copy WAL frames back into the database without blocking readers.

    PASSIVE is the hot-path mode: it checkpoints what it can and returns.
    TRUNCATE stays reserved for idle maintenance, where the file can be shrunk.
    The returned triple is SQLite's (busy, log, checkpointed).
    """
    if mode not in _WAL_CHECKPOINT_MODES:
        raise ValueError(f"unsupported WAL checkpoint mode: {mode}")
    database = Path(path)
    if not database.exists():
        return None
    connection = sqlite3.connect(database, timeout=5.0)
    try:
        connection.execute("PRAGMA busy_timeout = 5000")
        row = connection.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
    finally:
        connection.close()
    if row is None:
        return None
    return int(row[0]), int(row[1]), int(row[2])


class Repository:
    """Append-only access to the local SQLite database."""

    _READY_PATHS: dict[str, int] = {}
    _READY_LOCK = threading.Lock()

    def _ready_key(self) -> str | None:
        try:
            return str(Path(self.path).resolve())
        except OSError:
            return None

    def model_runs(self, limit: int = 1) -> list[dict[str, Any]]:
        """Recent model runs with decoded metrics; read-only, never mutates DB."""
        with self.connection(ensure_schema=False, read_only=True) as connection:
            rows = connection.execute(
                "SELECT run_id, created_at, metrics_json FROM model_runs "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (max(0, int(limit)),),
            ).fetchall()
        runs: list[dict[str, Any]] = []
        for row in rows:
            try:
                metrics = json.loads(row["metrics_json"] or "{}")
            except (TypeError, ValueError):
                metrics = {}
            runs.append(
                {
                    "run_id": row["run_id"],
                    "created_at": row["created_at"],
                    "metrics": metrics if isinstance(metrics, dict) else {},
                }
            )
        return runs

    def status(self, *, expected_bookmakers: Any = None) -> dict[str, Any]:
        """Read-only status snapshot. Never creates or mutates DB files.

        ``expected_bookmakers`` optionally restricts the stale-adapter count
        to adapters the worker currently polls; health rows of decommissioned
        adapters (e.g. pari/bettery after the json_family dedup) would
        otherwise warn forever.
        """
        path = Path(self.path)
        from betdash import __version__

        payload: dict[str, Any] = {
            "ok": True,
            "version": __version__,
            "workers_started": False,
            "adapters": [],
            "training": {"started": False, "last_run_id": None},
            "predictions": 0,
            "snapshots": 0,
            "db_path": self.path,
            "db_exists": path.exists(),
            "db_readable": True,
            "degraded_adapters": 0,
            "adapter_errors": 0,
            "rows_parsed": 0,
            "rows_dropped": 0,
            "parse_errors": 0,
        }
        if not path.exists():
            return payload
        try:
            with self.connection(ensure_schema=False, read_only=True) as conn:
                try:
                    conn.execute("SELECT 1")
                except sqlite3.Error as exc:
                    payload["ok"] = False
                    payload["db_readable"] = False
                    payload["error"] = f"{type(exc).__name__}: {exc}"
                    return payload
                try:
                    adapters = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT * FROM adapter_health ORDER BY bookmaker"
                        ).fetchall()
                    ]
                    payload["adapters"] = adapters
                    stale_names = _refresh_adapter_freshness(adapters)
                    if expected_bookmakers is not None:
                        expected = {str(name) for name in expected_bookmakers}
                        stale_names = [name for name in stale_names if name in expected]
                    payload["stale_adapters"] = len(stale_names)
                    payload["stale_adapter_names"] = stale_names
                    degraded = [
                        a for a in adapters if str(a.get("status")) not in {"ok", "healthy", "idle"}
                    ]
                    payload["degraded_adapters"] = len(degraded)
                    payload["adapter_errors"] = sum(
                        int(a.get("error_count") or 0) for a in adapters
                    )
                    payload["rows_parsed"] = sum(int(a.get("rows_parsed") or 0) for a in adapters)
                    payload["rows_dropped"] = sum(int(a.get("rows_dropped") or 0) for a in adapters)
                    payload["parse_errors"] = sum(int(a.get("parse_errors") or 0) for a in adapters)
                except sqlite3.Error as exc:
                    payload["ok"] = False
                    payload["db_readable"] = False
                    payload["error"] = f"{type(exc).__name__}: {exc}"
                for key, query in (
                    ("predictions", "SELECT COUNT(*) c FROM predictions"),
                    ("snapshots", "SELECT COUNT(*) c FROM odds_snapshots"),
                ):
                    try:
                        row = conn.execute(query).fetchone()
                        payload[key] = int(row[0]) if row else 0
                    except sqlite3.Error as exc:
                        payload["ok"] = False
                        payload["db_readable"] = False
                        payload["error"] = f"{type(exc).__name__}: {exc}"
                try:
                    row = conn.execute(
                        """
                        SELECT observed_at
                        FROM odds_snapshots
                        WHERE observed_at IS NOT NULL
                        ORDER BY julianday(observed_at) DESC, id DESC
                        LIMIT 1
                        """
                    ).fetchone()
                    last = row[0] if row else None
                    payload["last_snapshot_at"] = last
                    if last:
                        from datetime import datetime

                        dt = _from_iso(str(last))
                        if dt is not None:
                            age = (datetime.now(UTC) - dt).total_seconds() / 60
                            payload["snapshot_age_minutes"] = round(age, 2)
                        else:
                            payload["snapshot_age_minutes"] = None
                except sqlite3.Error:
                    payload["last_snapshot_at"] = None
                    payload["snapshot_age_minutes"] = None
        except sqlite3.Error as exc:
            payload["ok"] = False
            payload["db_readable"] = False
            payload["error"] = f"{type(exc).__name__}: {exc}"
        return payload

    def _schema_version(self) -> int | None:
        """Cheap schema fingerprint: SQLite bumps this on every DDL change.

        Reading a single PRAGMA is far cheaper than hashing the whole
        ``sqlite_master`` on every connection, yet still detects tables/indexes
        changed by another process or by tests that recreate legacy schemas.
        """
        try:
            connection = sqlite3.connect(self.path)
        except sqlite3.Error:
            return None
        try:
            row = connection.execute("PRAGMA schema_version").fetchone()
            return int(row[0]) if row else None
        except sqlite3.Error:
            return None
        finally:
            connection.close()

    def _schema_ready(self) -> bool:
        key = self._ready_key()
        if key is None:
            return False
        version = self._schema_version()
        if version is None:
            return False
        with self._READY_LOCK:
            return self._READY_PATHS.get(key) == version

    def _mark_schema_ready(self) -> None:
        key = self._ready_key()
        if key is None:
            return
        version = self._schema_version()
        if version is None:
            return
        with self._READY_LOCK:
            self._READY_PATHS[key] = version

    def __init__(self, path: str, *, init: bool = True):
        self.path = path
        if init:
            init_db(path)

    def _apply_schema_ensures(self, connection: sqlite3.Connection) -> None:
        """Apply idempotent schema upgrades atomically for writable connections."""
        connection.execute("BEGIN IMMEDIATE")
        try:
            self._ensure_odds_snapshot_columns(connection)
            self._ensure_prediction_columns(connection)
            self._ensure_result_columns(connection)
            self._ensure_canonical_close_column(connection)
            self._ensure_adapter_health_columns(connection)
            self._ensure_bet_risk_columns(connection)
            self._ensure_new_tables(connection)
            self._ensure_event_indexes(connection)
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    @contextmanager
    def connection(
        self, *, ensure_schema: bool = True, read_only: bool = False
    ) -> Iterator[sqlite3.Connection]:
        """Public connection context manager for repository callers."""
        # A legacy database may be missing newer columns; migrate it through a
        # writable connection once before serving read-only callers.
        if read_only and ensure_schema and not self._schema_ready():
            read_only = False
        if read_only:
            uri = f"{Path(self.path).resolve().as_uri()}?mode=ro"
            connection = sqlite3.connect(uri, uri=True)
        else:
            connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        _apply_sqlite_memory_pragmas(connection)
        if read_only:
            with suppress(sqlite3.OperationalError):
                connection.execute("PRAGMA query_only = ON")
        else:
            _apply_sqlite_wal_pragmas(connection)
        ready = self._schema_ready() if (ensure_schema and not read_only) else True
        try:
            if ensure_schema and not read_only and not ready:
                self._apply_schema_ensures(connection)
                self._mark_schema_ready()
            yield connection
            if not read_only and connection.in_transaction:
                connection.commit()
        except Exception:
            if not read_only and connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    _connect = connection

    @staticmethod
    def _ensure_event_indexes(connection: sqlite3.Connection) -> None:
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_canonical_events_start_at ON canonical_events(start_at)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_canonical_events_sport_start_at ON canonical_events(sport, start_at)"
        )
        # Corrections are rare; a partial index keeps the health-count query
        # from scanning the whole append-only snapshots table on every render.
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_odds_snapshots_correction "
            "ON odds_snapshots(correction_type, bookmaker) WHERE correction_type IS NOT NULL"
        )
        # Redundant with table PK prefixes / legacy duplicates; safe to drop.
        for name in (
            "idx_score_distributions_event",
            "idx_closing_event",
            "idx_closing_book_event",
        ):
            connection.execute(f"DROP INDEX IF EXISTS {name}")
        # Hot-path read indexes missing from old DBs.
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_predictions_model_run ON predictions(model_run_id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_results_source_date ON results(source, event_date)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_score_distributions_run ON score_distributions(model_run_id)"
        )

    @staticmethod
    def _ensure_new_tables(connection: sqlite3.Connection) -> None:
        statements = [
            """
            CREATE TABLE IF NOT EXISTS closing_lines (
                event_uid TEXT NOT NULL,
                market TEXT NOT NULL,
                line REAL,
                outcome TEXT NOT NULL,
                odds_closing REAL NOT NULL,
                bookmaker TEXT,
                captured_at TEXT NOT NULL,
                PRIMARY KEY (event_uid, market, line, outcome)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS closing_lines_book (
                event_uid TEXT NOT NULL,
                market TEXT NOT NULL,
                line REAL,
                outcome TEXT NOT NULL,
                bookmaker TEXT NOT NULL,
                odds_closing REAL NOT NULL,
                captured_at TEXT NOT NULL,
                PRIMARY KEY (event_uid, market, line, outcome, bookmaker)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS bets (
                bet_id TEXT PRIMARY KEY,
                prediction_id TEXT NOT NULL,
                event_uid TEXT NOT NULL,
                market TEXT NOT NULL,
                line REAL,
                outcome TEXT NOT NULL,
                stake REAL NOT NULL,
                odds_taken REAL NOT NULL,
                bookmaker TEXT,
                placed_at TEXT NOT NULL,
                settled_at TEXT,
                result INTEGER,
                pnl REAL,
                bankroll_before REAL,
                bankroll_after REAL,
                notes TEXT,
                risk_status TEXT,
                risk_reasons TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_bets_event ON bets(event_uid)",
            "CREATE INDEX IF NOT EXISTS idx_bets_pending ON bets(settled_at) WHERE settled_at IS NULL",
            """
            CREATE TABLE IF NOT EXISTS prediction_outcomes (
                prediction_id TEXT PRIMARY KEY,
                event_uid TEXT NOT NULL,
                market TEXT NOT NULL,
                outcome TEXT NOT NULL,
                model_prob REAL NOT NULL,
                odds_decimal REAL,
                actual INTEGER NOT NULL,
                brier REAL NOT NULL,
                log_loss REAL NOT NULL,
                clv REAL,
                settled_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_prediction_outcomes_event ON prediction_outcomes(event_uid)",
            """
            CREATE TABLE IF NOT EXISTS bankroll (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                amount REAL NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "INSERT OR IGNORE INTO bankroll(id, amount, updated_at) VALUES (1, 0, strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))",
            """
            CREATE TABLE IF NOT EXISTS tournaments (
                tournament_key TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                tour TEXT,
                surface TEXT,
                court_pace_index REAL,
                altitude_m REAL,
                ball_brand TEXT,
                ball_speed_factor REAL,
                ball_softness REAL,
                notes TEXT,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS score_distributions (
                event_uid TEXT NOT NULL,
                model_run_id TEXT NOT NULL,
                provider TEXT NOT NULL CHECK (provider IN ('empirical', 'markov', 'blend')),
                observed_at TEXT NOT NULL,
                distribution_json TEXT NOT NULL,
                p1_prob REAL NOT NULL,
                blend_weight REAL NOT NULL DEFAULT 0.5,
                PRIMARY KEY (event_uid, model_run_id, provider)
            )
            """,
            # redundant with PK prefix but kept for old DBs; drop handled in ensure_event_indexes cleanup.
            "CREATE INDEX IF NOT EXISTS idx_score_distributions_event ON score_distributions(event_uid)",
        ]
        for stmt in statements:
            connection.execute(stmt)
        score_cols = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(score_distributions)").fetchall()
        }
        if "blend_weight" not in score_cols:
            connection.execute(
                "ALTER TABLE score_distributions ADD COLUMN blend_weight REAL NOT NULL DEFAULT 0.5"
            )

    @staticmethod
    def _ensure_odds_snapshot_columns(connection: sqlite3.Connection) -> None:
        cols = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(odds_snapshots)").fetchall()
        }
        if "line" not in cols:
            connection.execute("ALTER TABLE odds_snapshots ADD COLUMN line REAL")
        if "line_key" not in cols:
            connection.execute(
                "ALTER TABLE odds_snapshots ADD COLUMN line_key REAL NOT NULL DEFAULT -1e308"
            )
            connection.execute(
                "UPDATE odds_snapshots SET line_key = COALESCE(line, -1e308) WHERE line_key IS NULL OR line_key = -1e308"
            )
        for name, column_type in (
            ("payload_hash", "TEXT"),
            ("market_version", "TEXT"),
            ("correction_type", "TEXT"),
            ("supersedes", "INTEGER"),
            ("run_id", "TEXT"),
        ):
            if name not in cols:
                connection.execute(f"ALTER TABLE odds_snapshots ADD COLUMN {name} {column_type}")
        # Inspect which UNIQUE indexes already exist so a large table is not
        # rebuilt only to drop the result (fresh schemas have a table-level
        # UNIQUE autoindex; legacy schemas may have an explicit unique index).
        index_rows = connection.execute("PRAGMA index_list(odds_snapshots)").fetchall()
        unique_names = {str(r[1]) for r in index_rows if len(r) > 2 and int(r[2]) == 1}
        has_auto = any(name.startswith("sqlite_autoindex_odds_snapshots") for name in unique_names)
        has_explicit_unique = bool(
            unique_names & {"idx_odds_snapshots_unique_key", "idx_odds_snapshots_upsert_key"}
        )
        if not has_auto and not has_explicit_unique:
            # Legacy tables may contain duplicates before the unique key existed.
            # Keep the earliest row per upsert key before enforcing uniqueness.
            connection.execute(
                """
                DELETE FROM odds_snapshots
                WHERE id NOT IN (
                    SELECT MIN(id)
                    FROM odds_snapshots
                    GROUP BY event_uid, bookmaker, market, outcome, line_key, observed_at, adapter_version
                )
                """
            )
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_odds_snapshots_unique_key "
                "ON odds_snapshots(event_uid, bookmaker, market, outcome, line_key, observed_at, adapter_version)"
            )
        elif not has_auto and "idx_odds_snapshots_upsert_key" in unique_names:
            # Rename the legacy unique index to the canonical name.
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_odds_snapshots_unique_key "
                "ON odds_snapshots(event_uid, bookmaker, market, outcome, line_key, observed_at, adapter_version)"
            )
        # Drop legacy duplicate indexes. Keep the explicit unique index only
        # when the table has no matching UNIQUE autoindex.
        for name in (
            "idx_odds_snapshots_upsert_key",
            "idx_odds_snapshots_adapter_version",
            *(["idx_odds_snapshots_unique_key"] if has_auto else []),
        ):
            connection.execute(f"DROP INDEX IF EXISTS {name}")

    def save_snapshots(self, rows: list[Snapshot], *, collapse_repeats: bool = False) -> int:
        """Insert snapshots, skipping keys that already exist.

        Returns the number of rows actually inserted. Existing rows are never
        modified, so a later snapshot with the same key is discarded. With
        ``collapse_repeats`` an unchanged price only advances ``observed_at``
        on the latest row of the series instead of appending a duplicate poll.
        """

        if not rows:
            return 0

        parameters = [
            (
                row.event_uid,
                row.bookmaker,
                row.market,
                row.outcome,
                row.line,
                float(row.line) if row.line is not None else -1e308,
                row.odds_decimal,
                _to_iso(row.observed_at),
                row.source_event_id,
                row.source_url,
                row.adapter_version,
                int(row.is_live),
                row.payload_hash,
                row.market_version,
                row.correction_type,
                row.supersedes,
                row.run_id,
            )
            for row in rows
        ]

        with self._connect() as connection:
            if collapse_repeats:
                parameters, updates = _collapse_repeated_prices(connection, parameters)
                if updates:
                    connection.executemany(_UPDATE_SNAPSHOT_OBSERVED, updates)
            before = connection.total_changes
            connection.executemany(_INSERT_SNAPSHOT, parameters)
            return connection.total_changes - before

    def save_ingest_batch(
        self,
        events: list[CanonicalEvent],
        snapshots: list[Snapshot],
        *,
        collapse_repeats: bool = False,
    ) -> int:
        """Persist canonical events and snapshots in one transaction."""

        if not events and not snapshots:
            return 0
        snapshot_params = [
            (
                row.event_uid,
                row.bookmaker,
                row.market,
                row.outcome,
                row.line,
                float(row.line) if row.line is not None else -1e308,
                row.odds_decimal,
                _to_iso(row.observed_at),
                row.source_event_id,
                row.source_url,
                row.adapter_version,
                int(row.is_live),
                row.payload_hash,
                row.market_version,
                row.correction_type,
                row.supersedes,
                row.run_id,
            )
            for row in snapshots
        ]
        with self._connect() as connection:
            self._ensure_canonical_close_column(connection)
            for event in events:
                connection.execute(
                    _UPSERT_CANONICAL_EVENT,
                    (
                        event.event_uid,
                        event.sport,
                        event.league,
                        json.dumps(sorted(event.participant_ids), ensure_ascii=False),
                        _to_iso(event.start_at),
                        event.mapping_confidence,
                        _to_iso(None),
                    ),
                )
            before = connection.total_changes
            if snapshot_params:
                if collapse_repeats:
                    snapshot_params, updates = _collapse_repeated_prices(
                        connection, snapshot_params
                    )
                    if updates:
                        connection.executemany(_UPDATE_SNAPSHOT_OBSERVED, updates)
                    before = connection.total_changes
                connection.executemany(_INSERT_SNAPSHOT, snapshot_params)
            return connection.total_changes - before

    def record_correction(self, snapshot: Snapshot, supersedes_id: int) -> int:
        """Append a correction row pointing at an earlier snapshot id."""
        params = (
            snapshot.event_uid,
            snapshot.bookmaker,
            snapshot.market,
            snapshot.outcome,
            snapshot.line,
            float(snapshot.line) if snapshot.line is not None else -1e308,
            snapshot.odds_decimal,
            _to_iso(snapshot.observed_at),
            snapshot.source_event_id,
            snapshot.source_url,
            f"{snapshot.adapter_version}#corr{int(supersedes_id)}",
            int(snapshot.is_live),
            snapshot.payload_hash,
            snapshot.market_version or snapshot.adapter_version,
            snapshot.correction_type or "provider",
            int(supersedes_id),
            snapshot.run_id,
        )
        with self._connect() as connection:
            cursor = connection.execute(_INSERT_SNAPSHOT, params)
            if cursor.rowcount:
                return int(cursor.lastrowid or 0)
            row = connection.execute(
                """
                SELECT id FROM odds_snapshots
                WHERE event_uid = ? AND bookmaker = ? AND market = ?
                  AND outcome = ? AND line_key = ? AND observed_at = ?
                  AND adapter_version = ? AND supersedes = ?
                """,
                (
                    snapshot.event_uid,
                    snapshot.bookmaker,
                    snapshot.market,
                    snapshot.outcome,
                    float(snapshot.line) if snapshot.line is not None else -1e308,
                    _to_iso(snapshot.observed_at),
                    f"{snapshot.adapter_version}#corr{int(supersedes_id)}",
                    int(supersedes_id),
                ),
            ).fetchone()
            return int(row["id"]) if row else 0

    def correction_counts_by_bookmaker(self) -> dict[str, int]:
        """Count appended correction rows per bookmaker."""
        with self.connection(read_only=True) as connection:
            rows = connection.execute(
                """
                SELECT bookmaker, COUNT(*) AS count
                FROM odds_snapshots
                WHERE correction_type IS NOT NULL
                GROUP BY bookmaker
                """
            ).fetchall()
        return {str(row["bookmaker"]): int(row["count"]) for row in rows}

    def last_snapshots(self, event_uid: str) -> list[Snapshot]:
        """Return the latest stored price per bookmaker, market, outcome and line."""

        with self.connection(read_only=True) as connection:
            rows = connection.execute(_LATEST_SNAPSHOTS, (event_uid,)).fetchall()
        return [_snapshot_from_row(row) for row in rows]

    def last_snapshots_many(self, event_uids: list[str]) -> dict[str, list[Snapshot]]:
        """Return latest snapshots for each requested event in one batched query.

        Per-event output ordering is preserved: the list for each event is
        ordered by ``bookmaker, market, outcome, line``.
        """
        if not event_uids:
            return {}

        by_event: dict[str, list[Snapshot]] = {event_uid: [] for event_uid in event_uids}
        batch_size = 500
        for offset in range(0, len(event_uids), batch_size):
            chunk = event_uids[offset : offset + batch_size]
            placeholders = ", ".join("?" for _ in chunk)
            sql = _LATEST_SNAPSHOTS_MANY.format(placeholders=placeholders)
            with self.connection(read_only=True) as connection:
                rows = connection.execute(sql, chunk).fetchall()
            for row in rows:
                event_uid = str(row["event_uid"])
                by_event.setdefault(event_uid, []).append(_snapshot_from_row(row))
        return by_event

    def event_uids_with_snapshots_after(self, snapshot_id: int) -> set[str]:
        """Event uids that received at least one snapshot with id > snapshot_id."""
        with self.connection(read_only=True) as connection:
            rows = connection.execute(
                "SELECT DISTINCT event_uid FROM odds_snapshots WHERE id > ?",
                (int(snapshot_id),),
            ).fetchall()
        return {str(row["event_uid"]) for row in rows}

    def snapshot_history(
        self,
        event_uid: str,
        market: str | None = None,
        outcome: str | None = None,
        line: float | None = None,
        limit: int = 200,
    ) -> list[Snapshot]:
        """Return chronological snapshots for an event, optionally filtered."""

        where = ["event_uid = ?"]
        params: list[object] = [event_uid]
        if market is not None:
            where.append("market = ?")
            params.append(market)
        if outcome is not None:
            where.append("outcome = ?")
            params.append(outcome)
        if line is None:
            where.append("line IS NULL")
        else:
            where.append("line = ?")
            params.append(float(line))
        params.append(max(1, min(int(limit), 2000)))
        sql = f"""
        SELECT event_uid, bookmaker, market, outcome, line, odds_decimal, observed_at,
               source_event_id, source_url, adapter_version, is_live,
               payload_hash, market_version, correction_type, supersedes, run_id
        FROM (
            SELECT event_uid, bookmaker, market, outcome, line, odds_decimal, observed_at,
                   source_event_id, source_url, adapter_version, is_live,
                   payload_hash, market_version, correction_type, supersedes, run_id, id
            FROM odds_snapshots
            WHERE {" AND ".join(where)}
            ORDER BY observed_at DESC, id DESC
            LIMIT ?
        )
        ORDER BY observed_at ASC, id ASC
        """
        with self.connection(read_only=True) as connection:
            rows = connection.execute(sql, tuple(params)).fetchall()
        return [_snapshot_from_row(row) for row in rows]

    def snapshot_history_many(
        self,
        requests: list[tuple[str, str | None, str | None, float | None]],
        *,
        limit: int = 120,
    ) -> dict[tuple[str, str | None, str | None, float | None], list[Snapshot]]:
        """Batched counterpart of :meth:`snapshot_history` for UI hot paths.

        A single query loads the full history for every requested event and the
        per-key tail is selected in Python. This removes the N+1 pattern where
        each rendered feed row opened its own SQLite cursor.
        """
        result: dict[tuple[str, str | None, str | None, float | None], list[Snapshot]] = {
            (str(uid or ""), market, outcome, line): [] for uid, market, outcome, line in requests
        }
        event_uids = list(dict.fromkeys(str(r[0]) for r in requests if r and r[0]))
        if not event_uids:
            return result

        tail = max(1, min(int(limit), 2000))
        grouped: dict[tuple[str, str | None, str | None, float | None], list[Snapshot]] = {}
        for offset in range(0, len(event_uids), 500):
            chunk = event_uids[offset : offset + 500]
            placeholders = ", ".join("?" for _ in chunk)
            sql = f"""
                SELECT event_uid, bookmaker, market, outcome, line, odds_decimal, observed_at,
                       source_event_id, source_url, adapter_version, is_live,
                       payload_hash, market_version, correction_type, supersedes, run_id
                FROM odds_snapshots
                WHERE event_uid IN ({placeholders})
                ORDER BY event_uid, observed_at, id
            """
            with self.connection(read_only=True) as connection:
                rows = connection.execute(sql, chunk).fetchall()
            for row in rows:
                key = (str(row["event_uid"]), row["market"], row["outcome"], row["line"])
                grouped.setdefault(key, []).append(_snapshot_from_row(row))

        for key in result:
            result[key] = grouped.get(key, [])[-tail:]
        return result

    def adapter_health(
        self,
        bookmaker: str | None = None,
        status: str | None = None,
        last_success: datetime | None = None,
        error_count: int | None = None,
        adapter_version: str | None = None,
    ) -> list[AdapterHealth] | None:
        """Return all adapter health rows, or upsert one when args are provided.

        Prefer `list_adapter_health()` for reads and `upsert_adapter_health()`
        for writes. This dual form is kept for backward compatibility.
        """

        if (
            bookmaker is None
            and status is None
            and last_success is None
            and error_count is None
            and adapter_version is None
        ):
            return self.list_adapter_health()

        if bookmaker is None or status is None or error_count is None or adapter_version is None:
            raise TypeError(
                "adapter_health upsert requires bookmaker, status, error_count, adapter_version"
            )
        self.upsert_adapter_health(
            AdapterHealth(
                bookmaker=bookmaker,
                status=status,
                last_success=last_success,
                error_count=error_count,
                adapter_version=adapter_version,
            )
        )
        return None

    def list_adapter_health(self) -> list[AdapterHealth]:
        """Return all adapter health rows."""
        with self.connection(read_only=True) as connection:
            rows = connection.execute(
                """
                SELECT bookmaker, status, last_success, error_count, adapter_version,
                       last_error, rows_last_poll, payload_hash, freshness_sec,
                       rows_parsed, rows_dropped, parse_errors
                FROM adapter_health
                ORDER BY bookmaker
                """
            ).fetchall()
        out: list[AdapterHealth] = []
        for row in rows:
            keys = set(row.keys())
            out.append(
                AdapterHealth(
                    bookmaker=row["bookmaker"],
                    status=row["status"],
                    last_success=_from_iso(row["last_success"]),
                    error_count=row["error_count"],
                    adapter_version=row["adapter_version"],
                    last_error=row["last_error"] if "last_error" in keys else None,
                    rows_last_poll=row["rows_last_poll"] if "rows_last_poll" in keys else None,
                    payload_hash=row["payload_hash"] if "payload_hash" in keys else None,
                    freshness_sec=float(row["freshness_sec"])
                    if "freshness_sec" in keys and row["freshness_sec"] is not None
                    else None,
                    rows_parsed=int(row["rows_parsed"])
                    if "rows_parsed" in keys and row["rows_parsed"] is not None
                    else None,
                    rows_dropped=int(row["rows_dropped"])
                    if "rows_dropped" in keys and row["rows_dropped"] is not None
                    else None,
                    parse_errors=int(row["parse_errors"])
                    if "parse_errors" in keys and row["parse_errors"] is not None
                    else None,
                )
            )
        return out

    def health(self) -> list[AdapterHealth]:
        """Alias used by collector-facing interface."""
        return self.list_adapter_health()

    def upsert_adapter_health(self, health: AdapterHealth) -> None:
        """Record the latest adapter state, replacing the previous one."""

        with self._connect() as connection:
            connection.execute(
                _UPSERT_ADAPTER_HEALTH,
                (
                    health.bookmaker,
                    health.status,
                    _to_iso(health.last_success),
                    health.error_count,
                    health.adapter_version,
                    getattr(health, "last_error", None),
                    getattr(health, "rows_last_poll", None),
                    getattr(health, "payload_hash", None),
                    getattr(health, "freshness_sec", None),
                    getattr(health, "rows_parsed", None),
                    getattr(health, "rows_dropped", None),
                    getattr(health, "parse_errors", None),
                ),
            )

    def upsert_canonical_event(
        self, event: CanonicalEvent, market_close_at: datetime | None = None
    ) -> None:
        """Insert or replace a canonical event used for result resolution."""

        with self._connect() as connection:
            self._ensure_canonical_close_column(connection)
            connection.execute(
                _UPSERT_CANONICAL_EVENT,
                (
                    event.event_uid,
                    event.sport,
                    event.league,
                    # event_uid is order-independent, so store a sorted order
                    # to make p1/p2 mean the same player across bookmakers.
                    json.dumps(sorted(event.participant_ids), ensure_ascii=False),
                    _to_iso(event.start_at),
                    event.mapping_confidence,
                    _to_iso(market_close_at),
                ),
            )

    def set_market_close_at(self, event_uid: str, market_close_at: datetime) -> None:
        """Persist authoritative market close time for a canonical event."""

        with self._connect() as connection:
            self._ensure_canonical_close_column(connection)
            connection.execute(
                """
                UPDATE canonical_events
                SET market_close_at = ?
                WHERE event_uid = ?
                """,
                (_to_iso(market_close_at), event_uid),
            )

    def close_markets_for_started_events(self, now: datetime | None = None) -> int:
        """Set ``market_close_at`` once for started events from their last pre-start quote.

        The close time is the latest ``odds_snapshots.observed_at`` recorded before
        ``start_at``. Events that already have a close time, have not started yet,
        or have no pre-start snapshot are left untouched.
        """

        moment = _to_iso(now or datetime.now(UTC))
        with self._connect() as connection:
            self._ensure_canonical_close_column(connection)
            cursor = connection.execute(
                """
                UPDATE canonical_events
                SET market_close_at = (
                    SELECT o.observed_at
                    FROM odds_snapshots o
                    WHERE o.event_uid = canonical_events.event_uid
                      AND julianday(o.observed_at) < julianday(canonical_events.start_at)
                    ORDER BY julianday(o.observed_at) DESC, o.id DESC
                    LIMIT 1
                )
                WHERE market_close_at IS NULL
                  AND start_at IS NOT NULL
                  AND julianday(start_at) <= julianday(?)
                  AND EXISTS (
                      SELECT 1
                      FROM odds_snapshots o
                      WHERE o.event_uid = canonical_events.event_uid
                        AND julianday(o.observed_at) < julianday(canonical_events.start_at)
                  )
                """,
                (moment,),
            )
            return int(cursor.rowcount)

    def market_close_at(self, event_uid: str) -> datetime | None:
        """Return authoritative market close time from canonical event storage."""

        with self._connect() as connection:
            self._ensure_canonical_close_column(connection)
            row = connection.execute(
                "SELECT market_close_at FROM canonical_events WHERE event_uid = ?",
                (event_uid,),
            ).fetchone()
            if row is None or row["market_close_at"] is None:
                # Backward-compatible fallback for legacy rows/tests that only seeded events table.
                row = connection.execute(
                    "SELECT market_close_at FROM events WHERE event_uid = ?",
                    (event_uid,),
                ).fetchone()
            if row is None or row["market_close_at"] is None:
                return None
            return _from_iso(row["market_close_at"])

    @staticmethod
    def _ensure_canonical_close_column(connection: sqlite3.Connection) -> None:
        cols = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(canonical_events)").fetchall()
        }
        if "market_close_at" not in cols:
            connection.execute("ALTER TABLE canonical_events ADD COLUMN market_close_at TEXT")

    def events_for_resolution(
        self,
        *,
        event_uids: list[str] | tuple[str, ...] | set[str] | None = None,
        sports: list[str] | tuple[str, ...] | set[str] | None = None,
        start_at_after: datetime | str | None = None,
    ) -> list[CanonicalEvent]:
        """Return canonical events as deterministic CanonicalEvent objects.

        Optional filters avoid loading the whole event table for hot UI paths.
        """

        query = """
            SELECT event_uid, sport, league, participant_ids, start_at, mapping_confidence
            FROM canonical_events
        """
        clauses: list[str] = []
        params: list[Any] = []
        if event_uids is not None:
            requested = list(dict.fromkeys(str(uid) for uid in event_uids))
            if not requested:
                return []
            placeholders = ", ".join("?" for _ in requested)
            clauses.append(f"event_uid IN ({placeholders})")
            params.extend(requested)
        if sports is not None:
            wanted = [str(s) for s in sports if str(s)]
            if not wanted:
                return []
            placeholders = ", ".join("?" for _ in wanted)
            clauses.append(f"sport IN ({placeholders})")
            params.extend(wanted)
        if start_at_after is not None:
            clauses.append("start_at >= ?")
            params.append(
                _to_iso(start_at_after)
                if isinstance(start_at_after, datetime)
                else str(start_at_after)
            )
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY event_uid"

        with self.connection(read_only=True) as connection:
            rows = connection.execute(query, params).fetchall()
        events: list[CanonicalEvent] = []
        for row in rows:
            raw_ids = json.loads(row["participant_ids"])
            participant_ids = tuple(str(value) for value in raw_ids)
            start_at = _from_iso(row["start_at"])
            if start_at is None:
                continue
            events.append(
                CanonicalEvent(
                    event_uid=row["event_uid"],
                    sport=row["sport"],
                    league=row["league"],
                    participant_ids=participant_ids,
                    start_at=start_at,
                    mapping_confidence=float(row["mapping_confidence"]),
                )
            )
        return events

    def save_result(self, event_uid: str, result: ResultRow) -> bool:
        """Store an accepted result row; return True only when inserted.

        Guards against the same normalized pair+date+source being stored under a
        different event_uid (double Elo count). The final insert is atomic to
        avoid a check-then-insert race.
        """

        from betdash.normalize.registry import normalize_name

        a = normalize_name(result.participant_a)
        b = normalize_name(result.participant_b)
        pair = tuple(sorted((a, b)))
        with self._connect() as connection:
            self._ensure_result_columns(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                existing = connection.execute(
                    """
                    SELECT event_uid, participant_a, participant_b
                    FROM results
                    WHERE source = ? AND event_date = ?
                    """,
                    (result.source, result.date),
                ).fetchall()
                for row in existing:
                    other = tuple(
                        sorted(
                            (
                                normalize_name(str(row["participant_a"] or "")),
                                normalize_name(str(row["participant_b"] or "")),
                            )
                        )
                    )
                    if other == pair and str(row["event_uid"]) != str(event_uid):
                        return False
                cursor = connection.execute(
                    """
                    INSERT INTO results (
                        event_uid, participant_a, participant_b, score, league, event_date, source, comment,
                        created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (event_uid, source) DO NOTHING
                    """,
                    (
                        event_uid,
                        result.participant_a,
                        result.participant_b,
                        result.score,
                        result.league,
                        result.date,
                        result.source,
                        getattr(result, "comment", ""),
                        _to_iso(datetime.now(UTC)),
                    ),
                )
                connection.commit()
                return cursor.rowcount == 1
            except Exception:
                connection.rollback()
                raise

    def results(self, event_uid: str | None = None) -> list[dict]:
        """Return stored result rows, optionally filtered by event_uid."""

        query = """
            SELECT event_uid, participant_a, participant_b, score, league, event_date, source, comment, created_at
            FROM results
        """
        params: tuple[object, ...] = ()
        if event_uid is not None:
            query += " WHERE event_uid = ?"
            params = (event_uid,)
        query += " ORDER BY event_date, id"
        with self.connection(read_only=True) as connection:
            rows = connection.execute(query, params).fetchall()
        return [
            {
                "event_uid": row["event_uid"],
                "participant_a": row["participant_a"],
                "participant_b": row["participant_b"],
                "score": row["score"],
                "league": row["league"],
                "event_date": row["event_date"],
                "source": row["source"],
                "comment": row["comment"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    @staticmethod
    def _ensure_result_columns(connection: sqlite3.Connection) -> None:
        cols = {row["name"] for row in connection.execute("PRAGMA table_info(results)").fetchall()}
        if "comment" not in cols:
            connection.execute("ALTER TABLE results ADD COLUMN comment TEXT")

    @staticmethod
    def _ensure_bet_risk_columns(connection: sqlite3.Connection) -> None:
        cols = {row["name"] for row in connection.execute("PRAGMA table_info(bets)").fetchall()}
        if "risk_status" not in cols:
            connection.execute("ALTER TABLE bets ADD COLUMN risk_status TEXT")
        if "risk_reasons" not in cols:
            connection.execute("ALTER TABLE bets ADD COLUMN risk_reasons TEXT")

    @staticmethod
    def _ensure_prediction_columns(connection: sqlite3.Connection) -> None:
        cols = {
            row["name"] for row in connection.execute("PRAGMA table_info(predictions)").fetchall()
        }
        for name, ddl in {
            "prediction_id": "ALTER TABLE predictions ADD COLUMN prediction_id TEXT",
            "line": "ALTER TABLE predictions ADD COLUMN line REAL",
            "bookmaker": "ALTER TABLE predictions ADD COLUMN bookmaker TEXT",
            "decision_observed_at": "ALTER TABLE predictions ADD COLUMN decision_observed_at TEXT",
            "closing_odds": "ALTER TABLE predictions ADD COLUMN closing_odds REAL",
            "clv": "ALTER TABLE predictions ADD COLUMN clv REAL",
            "actual_outcome": "ALTER TABLE predictions ADD COLUMN actual_outcome INTEGER",
            "settled_at": "ALTER TABLE predictions ADD COLUMN settled_at TEXT",
            "raw_model_prob": "ALTER TABLE predictions ADD COLUMN raw_model_prob REAL",
            "market_prob": "ALTER TABLE predictions ADD COLUMN market_prob REAL",
            "market_coverage": "ALTER TABLE predictions ADD COLUMN market_coverage INTEGER",
            "market_observed_at": "ALTER TABLE predictions ADD COLUMN market_observed_at TEXT",
            "reasons_json": "ALTER TABLE predictions ADD COLUMN reasons_json TEXT",
        }.items():
            if name not in cols:
                connection.execute(ddl)
        # Older databases gained prediction_id via ALTER TABLE, so existing
        # rows are NULL. backfill_clv() updates by prediction_id and would
        # silently update nothing without this backfill.
        needs_backfill = connection.execute(
            "SELECT 1 FROM predictions WHERE prediction_id IS NULL OR prediction_id = '' LIMIT 1"
        ).fetchone()
        if needs_backfill is not None:
            connection.execute(
                "UPDATE predictions SET prediction_id = lower(hex(randomblob(16))) "
                "WHERE prediction_id IS NULL OR prediction_id = ''"
            )
        # indexes created only after columns exist
        cols = {
            row["name"] for row in connection.execute("PRAGMA table_info(predictions)").fetchall()
        }
        if "clv" in cols:
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_predictions_event ON predictions(event_uid)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_predictions_clv ON predictions(clv) WHERE clv IS NOT NULL"
            )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_predictions_prediction_id "
            "ON predictions(prediction_id) WHERE prediction_id IS NOT NULL"
        )

    @staticmethod
    def _ensure_adapter_health_columns(connection: sqlite3.Connection) -> None:
        cols = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(adapter_health)").fetchall()
        }
        for name, ddl in {
            "last_error": "ALTER TABLE adapter_health ADD COLUMN last_error TEXT",
            "rows_last_poll": "ALTER TABLE adapter_health ADD COLUMN rows_last_poll INTEGER",
            "payload_hash": "ALTER TABLE adapter_health ADD COLUMN payload_hash TEXT",
            "freshness_sec": "ALTER TABLE adapter_health ADD COLUMN freshness_sec REAL",
            "rows_parsed": "ALTER TABLE adapter_health ADD COLUMN rows_parsed INTEGER",
            "rows_dropped": "ALTER TABLE adapter_health ADD COLUMN rows_dropped INTEGER",
            "parse_errors": "ALTER TABLE adapter_health ADD COLUMN parse_errors INTEGER",
        }.items():
            if name not in cols:
                connection.execute(ddl)

    @staticmethod
    def _insert_predictions(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
        before = conn.total_changes
        conn.executemany(
            """
            INSERT INTO predictions (
                prediction_id, model_run_id, event_uid, market, outcome, line, model_prob,
                odds_decimal, bookmaker, observed_at, decision_observed_at, event_start_at,
                raw_model_prob, market_prob, market_coverage, market_observed_at, reasons_json,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    r.get("prediction_id") or str(__import__("uuid").uuid4()),
                    r.get("model_run_id"),
                    r["event_uid"],
                    r.get("market", "match_winner"),
                    r.get("outcome", "p1"),
                    float(r["line"]) if r.get("line") is not None else None,
                    float(r.get("model_prob", 0.5)),
                    float(r["odds_decimal"]) if r.get("odds_decimal") is not None else None,
                    r.get("bookmaker"),
                    _to_iso(r.get("observed_at")) or _to_iso(datetime.now(UTC)),
                    _to_iso(r.get("decision_observed_at") or r.get("observed_at")),
                    _to_iso(r.get("event_start_at")),
                    float(r["raw_model_prob"]) if r.get("raw_model_prob") is not None else None,
                    float(r["market_prob"]) if r.get("market_prob") is not None else None,
                    int(r["market_coverage"]) if r.get("market_coverage") is not None else None,
                    _to_iso(r.get("market_observed_at")),
                    json.dumps(r.get("reasons", []), ensure_ascii=False)
                    if not isinstance(r.get("reasons_json"), str)
                    else r.get("reasons_json"),
                    _to_iso(r.get("created_at")) or _to_iso(datetime.now(UTC)),
                )
                for r in rows
            ],
        )
        return conn.total_changes - before

    @staticmethod
    def _delete_prediction_rows(conn: sqlite3.Connection, run_id: str) -> None:
        conn.execute(
            "DELETE FROM prediction_outcomes WHERE prediction_id IN (SELECT prediction_id FROM predictions WHERE model_run_id = ?)",
            (run_id,),
        )
        conn.execute(
            "DELETE FROM prediction_result_links WHERE prediction_event_uid IN (SELECT event_uid FROM predictions WHERE model_run_id = ?)",
            (run_id,),
        )
        conn.execute("DELETE FROM predictions WHERE model_run_id = ?", (run_id,))

    def save_predictions(self, rows: list[dict[str, Any]]) -> int:
        """Replace predictions for a model run in one transaction."""
        if not rows:
            return 0
        run_ids = sorted({str(r.get("model_run_id")) for r in rows if r.get("model_run_id")})
        with self._connect() as conn:
            self._ensure_prediction_columns(conn)
            for run_id in run_ids:
                self._delete_prediction_rows(conn, run_id)
            return self._insert_predictions(conn, rows)

    def replace_predictions(self, run_id: str, rows: list[dict[str, Any]]) -> int:
        """Atomically replace every prediction of ``run_id``, including with an empty set.

        ``save_predictions([])`` cannot clear a run because an empty list carries
        no run id; the trainer's no-op refresh needs that to drop stale rows.
        """
        with self._connect() as conn:
            self._ensure_prediction_columns(conn)
            self._delete_prediction_rows(conn, run_id)
            if not rows:
                return 0
            return self._insert_predictions(conn, rows)

    def predictions_for_run(self, run_id: str) -> list[dict[str, Any]]:
        """Return stored prediction rows for one run, ready to be re-inserted."""
        with self.connection(read_only=True) as conn:
            rows = conn.execute(
                """
                SELECT prediction_id, model_run_id, event_uid, market, outcome, line,
                       model_prob, odds_decimal, bookmaker, observed_at, decision_observed_at,
                       event_start_at, raw_model_prob, market_prob, market_coverage,
                       market_observed_at, reasons_json, created_at
                FROM predictions
                WHERE model_run_id = ?
                ORDER BY id
                """,
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def linked_prediction_event_uids(self) -> set[str]:
        """Return prediction-event uids that have a linked result row."""
        with self.connection(read_only=True) as conn:
            rows = conn.execute(
                "SELECT DISTINCT prediction_event_uid FROM prediction_result_links"
            ).fetchall()
        return {str(row[0]) for row in rows}

    def linked_result_actuals(self) -> dict[str, dict[str, Any]]:
        """Return settled link labels for events whose result has another uid.

        A prediction event and its result often carry different canonical
        uids (bookmaker feed vs. results feed), so the trainer cannot join
        them by ``event_uid``.  The hourly linker already resolved those
        pairs; this method feeds the settled 1X2 outcome back into training
        so that market-bearing rows are not silently dropped.
        """
        with self.connection(read_only=True) as conn:
            rows = conn.execute(
                """
                SELECT l.prediction_event_uid AS event_uid,
                       p.actual_outcome AS actual,
                       r.score AS score
                FROM prediction_result_links l
                JOIN predictions p
                  ON p.event_uid = l.prediction_event_uid
                 AND p.market = 'match_winner'
                 AND p.outcome = 'p1'
                LEFT JOIN results r ON r.event_uid = l.result_event_uid
                WHERE p.actual_outcome IS NOT NULL
                GROUP BY l.prediction_event_uid, p.actual_outcome
                """
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        conflicting: set[str] = set()
        for row in rows:
            uid = str(row["event_uid"])
            if uid in conflicting:
                continue
            actual = int(row["actual"])
            existing = out.get(uid)
            if existing is not None and existing["actual"] != actual:
                out.pop(uid, None)
                conflicting.add(uid)
                continue
            out[uid] = {"actual": actual, "score": str(row["score"] or "")}
        return out

    def linked_result_rows(self) -> dict[str, dict[str, Any]]:
        """Return linked result rows keyed by prediction event uid.

        Bookmaker events and the results feed use different canonical uids.
        This maps each linked prediction event to the result row so callers
        such as blend-weight fitting can settle score distributions.
        """
        with self.connection(read_only=True) as conn:
            rows = conn.execute(
                """
                SELECT l.prediction_event_uid AS event_uid,
                       r.event_uid AS result_uid,
                       r.participant_a, r.participant_b, r.score, r.league,
                       r.event_date, r.source, r.comment, r.created_at
                FROM prediction_result_links l
                JOIN results r ON r.event_uid = l.result_event_uid
                ORDER BY l.prediction_event_uid, l.confidence DESC, r.event_date, r.id
                """
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        conflicts: set[str] = set()
        for row in rows:
            uid = str(row["event_uid"])
            if uid in conflicts:
                continue
            existing = out.get(uid)
            if existing is not None and existing["result_uid"] != str(row["result_uid"]):
                out.pop(uid, None)
                conflicts.add(uid)
                continue
            out[uid] = {
                "event_uid": str(row["result_uid"]),
                "result_uid": str(row["result_uid"]),
                "participant_a": row["participant_a"],
                "participant_b": row["participant_b"],
                "score": row["score"],
                "league": row["league"],
                "event_date": row["event_date"],
                "source": row["source"],
                "comment": row["comment"],
                "created_at": row["created_at"],
            }
        return out

    def save_score_distribution(self, row: dict[str, Any]) -> None:
        """Store one provider's score distribution for an event and model run."""
        self.save_score_distributions([row])

    def save_score_distributions(
        self,
        rows: list[dict[str, Any]],
        retention_per_event: int = 100,
    ) -> int:
        """Store score distributions in one transaction and cap history per event."""
        if not rows:
            return 0
        limit = max(1, int(retention_per_event))
        affected: set[str] = set()
        with self._connect() as conn:
            self._ensure_new_tables(conn)
            for row in rows:
                event_uid = str(row["event_uid"])
                affected.add(event_uid)
                observed = row.get("observed_at")
                if not isinstance(observed, str):
                    observed = _to_iso(observed) or _to_iso(datetime.now(UTC))
                conn.execute(
                    """
                    INSERT OR REPLACE INTO score_distributions (
                        event_uid, model_run_id, provider, observed_at,
                        distribution_json, p1_prob, blend_weight
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event_uid,
                        str(row["model_run_id"]),
                        str(row["provider"]),
                        observed,
                        json.dumps(
                            _encode_score_distribution(dict(row.get("distribution", {}))),
                            sort_keys=True,
                        ),
                        float(row.get("p1_prob", 0.5)),
                        float(row.get("blend_weight", 0.5)),
                    ),
                )
            for event_uid in affected:
                conn.execute(
                    """
                    DELETE FROM score_distributions
                    WHERE event_uid = ? AND rowid NOT IN (
                        SELECT rowid FROM score_distributions
                        WHERE event_uid = ?
                        ORDER BY observed_at DESC, model_run_id DESC
                        LIMIT ?
                    )
                    """,
                    (event_uid, event_uid, limit),
                )
            return len(rows)

    def iter_score_distributions(
        self,
        event_uid: str | None = None,
        model_run_id: str | None = None,
        event_uids: Any = None,
    ) -> Any:
        """Yield stored score distributions one row at a time, newest first.

        Streaming keeps large tables out of memory when callers only need
        per-row summaries. ``event_uids`` limits the scan to one set of events
        so unrelated rows are not decoded.
        """
        with self.connection(read_only=True) as conn:
            base = """
                SELECT event_uid, model_run_id, provider, observed_at, distribution_json, p1_prob, blend_weight
                FROM score_distributions
                WHERE 1 = 1
            """
            params: list[Any] = []
            if event_uid is not None:
                base += " AND event_uid = ?"
                params.append(event_uid)
            if model_run_id is not None:
                base += " AND model_run_id = ?"
                params.append(model_run_id)
            wanted: list[str] = []
            if event_uids is not None:
                wanted = [str(uid) for uid in event_uids if str(uid)]
                if not wanted:
                    return
            if wanted:
                for offset in range(0, len(wanted), 500):
                    chunk = wanted[offset : offset + 500]
                    placeholders = ", ".join("?" for _ in chunk)
                    query = (
                        base
                        + f" AND event_uid IN ({placeholders})"
                        + " ORDER BY observed_at DESC, event_uid, provider"
                    )
                    for row in conn.execute(query, params + chunk):
                        item = dict(row)
                        item["distribution"] = _decode_score_distribution(
                            json.loads(item.pop("distribution_json"))
                        )
                        yield item
                return
            query = base + " ORDER BY observed_at DESC, event_uid, provider"
            for row in conn.execute(query, params):
                item = dict(row)
                item["distribution"] = _decode_score_distribution(
                    json.loads(item.pop("distribution_json"))
                )
                yield item

    def score_distributions(
        self,
        event_uid: str | None = None,
        model_run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Load stored score distributions, newest observation first."""
        return list(self.iter_score_distributions(event_uid=event_uid, model_run_id=model_run_id))

    def predictions(
        self, model_run_id: str | None = None, limit: int = 500
    ) -> list[dict[str, Any]]:
        with self.connection(read_only=True) as conn:
            query = """
                SELECT model_run_id, event_uid, market, outcome, line, model_prob, odds_decimal,
                       bookmaker, observed_at, event_start_at, created_at, reasons_json
                FROM predictions
            """
            params: list[Any] = []
            if model_run_id is not None:
                query += " WHERE model_run_id = ?"
                params.append(model_run_id)
            query += " ORDER BY created_at DESC, id DESC LIMIT ?"
            params.append(int(limit))
            rows = conn.execute(query, params).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            raw = item.pop("reasons_json", None)
            reasons: list[str] = []
            if isinstance(raw, str) and raw.strip():
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, list):
                        reasons = [str(x) for x in parsed if str(x).strip()]
                except Exception:
                    reasons = []
            item["reasons"] = reasons
            out.append(item)
        return out
