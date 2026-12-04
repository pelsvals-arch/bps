"""Small SQLite helpers shared by tests.

``with sqlite3.connect(...)`` commits or rolls back, but it does not close the
connection. Tests use this helper so every connection is closed deterministically
and does not surface as a ``ResourceWarning`` during garbage collection.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def sqlite_connection(path: str | Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()
