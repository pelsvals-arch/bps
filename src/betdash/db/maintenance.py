"""DB maintenance: retention/compaction helpers."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def prune_old_snapshots(
    db_path: str | Path, keep_days: int = 90, dry_run: bool = False
) -> dict[str, Any]:
    if keep_days < 1:
        return {"ok": False, "error": "keep_days_must_be_positive"}
    path = Path(db_path)
    if not path.exists():
        return {"ok": False, "error": "db_not_found", "db_path": str(path)}
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat(
        timespec="microseconds"
    )
    conn = sqlite3.connect(path)
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM odds_snapshots WHERE observed_at < ?",
            (cutoff,),
        ).fetchone()
        candidates = int(row[0] if row else 0)
        deleted = 0
        if not dry_run and candidates:
            conn.execute("DELETE FROM odds_snapshots WHERE observed_at < ?", (cutoff,))
            conn.commit()
            deleted = candidates
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
            conn.commit()
        return {
            "ok": True,
            "db_path": str(path),
            "keep_days": keep_days,
            "cutoff": cutoff,
            "candidates": candidates,
            "deleted": deleted,
            "dry_run": dry_run,
        }
    finally:
        conn.close()
