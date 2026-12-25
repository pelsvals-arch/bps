"""SQLite connection pragmas for memory and WAL bounds."""

from __future__ import annotations

import sqlite3
from pathlib import Path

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
