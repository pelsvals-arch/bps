"""SQLite backup utilities using the standard library backup API."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def backup_sqlite(
    db_path: str | Path,
    output: str | Path | None = None,
    *,
    keep: int | None = None,
) -> dict[str, Any]:
    if keep is not None and keep < 1:
        return {"ok": False, "error": "keep_must_be_positive"}
    src = Path(db_path)
    if not src.exists():
        return {"ok": False, "error": "db_not_found", "db_path": str(src)}

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if output is None:
        out = src.parent / "backups" / f"{src.stem}-{ts}{src.suffix or '.sqlite'}"
    else:
        out = Path(output)
    if out.resolve() == src.resolve():
        return {"ok": False, "error": "backup_target_same_as_source", "db_path": str(src)}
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

    pruned: list[str] = []
    if keep is not None and output is None:
        suffix = src.suffix or ".sqlite"
        pattern = f"{src.stem}-*{suffix}"
        candidates = sorted(
            (p for p in out.parent.glob(pattern) if p.is_file() and p.resolve() != out.resolve()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in candidates[max(0, keep - 1) :]:
            try:
                stale.unlink()
            except OSError:
                continue
            pruned.append(str(stale))

    return {
        "ok": True,
        "db_path": str(src),
        "backup_path": str(out),
        "bytes": out.stat().st_size,
        "created_at": ts,
        "pruned": pruned,
    }
