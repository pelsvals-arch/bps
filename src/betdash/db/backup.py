"""SQLite backup utilities using the standard library backup API."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def backup_sqlite(db_path: str | Path, output: str | Path | None = None) -> dict[str, Any]:
    src = Path(db_path)
    if not src.exists():
        return {"ok": False, "error": "db_not_found", "db_path": str(src)}

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if output is None:
        out = src.parent / "backups" / f"{src.stem}-{ts}{src.suffix or '.sqlite'}"
    else:
        out = Path(output)
    out.parent.mkdir(parents=True, exist_ok=True)

    # Use SQLite backup API for consistency even with WAL.
    src_uri = f"{src.resolve().as_uri()}?mode=ro"
    src_conn = sqlite3.connect(src_uri, uri=True, timeout=30)
    try:
        dst_conn = sqlite3.connect(out)
        try:
            src_conn.backup(dst_conn)
            dst_conn.commit()
        finally:
            dst_conn.close()
    finally:
        src_conn.close()

    return {
        "ok": True,
        "db_path": str(src),
        "backup_path": str(out),
        "bytes": out.stat().st_size,
        "created_at": ts,
    }
