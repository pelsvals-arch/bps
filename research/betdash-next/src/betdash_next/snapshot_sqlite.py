"""Create a standalone, immutable research snapshot from a SQLite database.

The production source is opened read-only and copied with SQLite's Online Backup
API so committed WAL content is included in a consistent backup boundary.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sqlite_uri(path: Path) -> str:
    return f"file:{quote(path.as_posix(), safe='/')}?mode=ro"


def _schema_fingerprint(connection: sqlite3.Connection) -> str:
    rows = connection.execute(
        """
        SELECT type, name, tbl_name, COALESCE(sql, '')
        FROM sqlite_master
        WHERE name NOT LIKE 'sqlite_%'
        ORDER BY type, name, tbl_name
        """
    ).fetchall()
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()



def verify_snapshot_manifest(
    snapshot_path: str | Path,
    manifest_path: str | Path | None = None,
) -> dict:
    """Fail closed unless the file matches a valid, standalone snapshot manifest."""
    snapshot = Path(snapshot_path).expanduser().resolve()
    manifest = (
        Path(manifest_path).expanduser().resolve()
        if manifest_path
        else snapshot.with_suffix(snapshot.suffix + ".manifest.json")
    )
    if not snapshot.is_file():
        raise FileNotFoundError(f"SQLite snapshot not found: {snapshot}")
    if not manifest.is_file():
        raise FileNotFoundError(f"snapshot manifest not found: {manifest}")
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"snapshot manifest is unreadable: {manifest}") from exc
    required = {
        "manifest_version",
        "snapshot_name",
        "snapshot_sha256",
        "snapshot_size_bytes",
        "schema_sha256",
        "integrity_check",
        "backup_method",
    }
    if not isinstance(payload, dict) or not required.issubset(payload):
        raise ValueError("snapshot manifest is missing required provenance fields")
    if payload["manifest_version"] != "1":
        raise ValueError("unsupported snapshot manifest version")
    if payload["snapshot_name"] != snapshot.name:
        raise ValueError("snapshot manifest names a different database file")
    if payload["integrity_check"] != "ok" or payload["backup_method"] != "sqlite3.Connection.backup":
        raise ValueError("manifest does not certify a validated Online Backup API snapshot")
    if payload["snapshot_size_bytes"] != snapshot.stat().st_size:
        raise ValueError("snapshot size does not match its manifest")
    if payload["snapshot_sha256"] != _sha256(snapshot):
        raise ValueError("snapshot SHA-256 does not match its manifest")

    connection = sqlite3.connect(_sqlite_uri(snapshot), uri=True, timeout=30)
    try:
        connection.execute("PRAGMA query_only = ON")
        integrity_rows = [row[0] for row in connection.execute("PRAGMA integrity_check")]
        if integrity_rows != ["ok"]:
            raise ValueError(f"snapshot integrity_check failed: {integrity_rows!r}")
        if payload["schema_sha256"] != _schema_fingerprint(connection):
            raise ValueError("snapshot schema fingerprint does not match its manifest")
    finally:
        connection.close()
    return payload

def create_snapshot(
    source_path: str | Path,
    snapshot_path: str | Path,
    manifest_path: str | Path | None = None,
    *,
    min_free_bytes: int = 64 * 1024 * 1024,
) -> dict:
    """Back up a SQLite source into a new standalone file and write provenance.

    The destination must not exist. The source is never opened for writing.
    """
    source = Path(source_path).expanduser().resolve()
    destination = Path(snapshot_path).expanduser().resolve()
    manifest = (
        Path(manifest_path).expanduser().resolve()
        if manifest_path
        else destination.with_suffix(destination.suffix + ".manifest.json")
    )
    if not source.is_file():
        raise FileNotFoundError(f"SQLite source not found: {source}")
    if destination == source or manifest in {source, destination}:
        raise ValueError("source, snapshot and manifest paths must be different")
    if min_free_bytes < 0:
        raise ValueError("min_free_bytes must be non-negative")
    if destination.exists() or manifest.exists():
        raise FileExistsError("snapshot and manifest destinations must not already exist")

    destination.parent.mkdir(parents=True, exist_ok=True)
    source_connection = sqlite3.connect(_sqlite_uri(source), uri=True, timeout=30)
    source_connection.row_factory = sqlite3.Row
    target_connection: sqlite3.Connection | None = None
    created_destination = False
    try:
        source_connection.execute("PRAGMA query_only = ON")
        page_count = int(source_connection.execute("PRAGMA page_count").fetchone()[0])
        page_size = int(source_connection.execute("PRAGMA page_size").fetchone()[0])
        estimated_bytes = page_count * page_size
        free_bytes = shutil.disk_usage(destination.parent).free
        if free_bytes < estimated_bytes + min_free_bytes:
            raise OSError(
                f"insufficient free space: need at least {estimated_bytes + min_free_bytes} bytes, "
                f"have {free_bytes}"
            )

        with destination.open("xb"):
            created_destination = True
        target_connection = sqlite3.connect(destination, timeout=30)
        source_connection.backup(target_connection, pages=256, sleep=0.05)
        target_connection.close()
        target_connection = None
    except Exception:
        if target_connection is not None:
            target_connection.close()
        source_connection.close()
        if created_destination:
            destination.unlink(missing_ok=True)
        raise
    else:
        source_connection.close()

    wal_sidecar = Path(f"{destination}-wal")
    shm_sidecar = Path(f"{destination}-shm")
    if wal_sidecar.exists() or shm_sidecar.exists():
        destination.unlink(missing_ok=True)
        wal_sidecar.unlink(missing_ok=True)
        shm_sidecar.unlink(missing_ok=True)
        raise RuntimeError("snapshot is not standalone: SQLite sidecar files remain after close")

    verification = sqlite3.connect(_sqlite_uri(destination), uri=True)
    try:
        verification.execute("PRAGMA query_only = ON")
        integrity_rows = [row[0] for row in verification.execute("PRAGMA integrity_check")]
        if integrity_rows != ["ok"]:
            raise RuntimeError(f"snapshot integrity_check failed: {integrity_rows!r}")
        schema_sha256 = _schema_fingerprint(verification)
        user_version = int(verification.execute("PRAGMA user_version").fetchone()[0])
        page_count = int(verification.execute("PRAGMA page_count").fetchone()[0])
    except Exception:
        verification.close()
        destination.unlink(missing_ok=True)
        raise
    verification.close()

    snapshot_hash = _sha256(destination)
    result = {
        "manifest_version": "1",
        "created_at_utc": datetime.now(UTC).isoformat(),
        "source_name": source.name,
        "snapshot_name": destination.name,
        "snapshot_sha256": snapshot_hash,
        "snapshot_size_bytes": destination.stat().st_size,
        "sqlite_version": sqlite3.sqlite_version,
        "schema_sha256": schema_sha256,
        "user_version": user_version,
        "page_count": page_count,
        "integrity_check": "ok",
        "backup_method": "sqlite3.Connection.backup",
        "source_open_mode": "read-only",
    }
    temporary_manifest = manifest.with_name(f".{manifest.name}.tmp")
    try:
        temporary_manifest.write_text(
            json.dumps(result, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        temporary_manifest.replace(manifest)
    except Exception:
        temporary_manifest.unlink(missing_ok=True)
        destination.unlink(missing_ok=True)
        raise
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="Production SQLite path; opened read-only")
    parser.add_argument("--output", required=True, help="New standalone snapshot path")
    parser.add_argument("--manifest", help="Manifest path; defaults beside snapshot")
    parser.add_argument("--min-free-bytes", type=int, default=64 * 1024 * 1024)
    args = parser.parse_args(argv)
    result = create_snapshot(
        args.source,
        args.output,
        args.manifest,
        min_free_bytes=args.min_free_bytes,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
