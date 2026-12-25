from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from betdash_next.snapshot_sqlite import create_snapshot


def _make_database(path):
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE matches (id INTEGER PRIMARY KEY, result TEXT NOT NULL)")
    connection.execute("INSERT INTO matches(result) VALUES ('first')")
    connection.commit()
    return connection


def test_snapshot_backup_includes_committed_wal_rows_and_is_immutable(tmp_path):
    source = tmp_path / "live.sqlite"
    connection = _make_database(source)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("INSERT INTO matches(result) VALUES ('committed-in-wal')")
    connection.commit()

    snapshot = tmp_path / "research" / "snapshot.sqlite"
    manifest_path = tmp_path / "research" / "snapshot.manifest.json"
    manifest = create_snapshot(source, snapshot, manifest_path, min_free_bytes=0)

    assert manifest["integrity_check"] == "ok"
    assert manifest["backup_method"] == "sqlite3.Connection.backup"
    assert manifest["snapshot_sha256"] == hashlib.sha256(snapshot.read_bytes()).hexdigest()

    connection.execute("INSERT INTO matches(result) VALUES ('after-backup')")
    connection.commit()
    connection.close()

    snapshot_connection = sqlite3.connect(f"file:{snapshot}?mode=ro", uri=True)
    try:
        rows = snapshot_connection.execute("SELECT result FROM matches ORDER BY id").fetchall()
    finally:
        snapshot_connection.close()
    assert rows == [("first",), ("committed-in-wal",)]
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["snapshot_sha256"] == manifest["snapshot_sha256"]


def test_snapshot_refuses_existing_destination_without_overwriting(tmp_path):
    source = tmp_path / "source.sqlite"
    connection = _make_database(source)
    connection.close()
    destination = tmp_path / "snapshot.sqlite"
    destination.write_bytes(b"preserve-me")

    with pytest.raises(FileExistsError):
        create_snapshot(source, destination, min_free_bytes=0)
    assert destination.read_bytes() == b"preserve-me"


def test_snapshot_rejects_source_destination_collision(tmp_path):
    source = tmp_path / "source.sqlite"
    connection = _make_database(source)
    connection.close()

    with pytest.raises(ValueError, match="different"):
        create_snapshot(source, source, min_free_bytes=0)


def test_snapshot_fails_closed_when_space_reserve_is_not_available(tmp_path, monkeypatch):
    source = tmp_path / "source.sqlite"
    connection = _make_database(source)
    connection.close()

    class Usage:
        free = 1

    monkeypatch.setattr("betdash_next.snapshot_sqlite.shutil.disk_usage", lambda _: Usage())
    destination = tmp_path / "snapshot.sqlite"
    with pytest.raises(OSError, match="insufficient free space"):
        create_snapshot(source, destination, min_free_bytes=1024)
    assert not destination.exists()
