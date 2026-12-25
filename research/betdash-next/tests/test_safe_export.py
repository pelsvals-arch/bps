from __future__ import annotations

import json
import sqlite3

import pytest

from betdash_next.safe_export import main
from betdash_next.snapshot_sqlite import create_snapshot, verify_snapshot_manifest


def _source_db(path):
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE results (
            event_uid TEXT, participant_a TEXT, participant_b TEXT, score TEXT,
            comment TEXT, league TEXT, event_date TEXT, source TEXT
        );
        CREATE TABLE canonical_events (event_uid TEXT, league TEXT, participant_ids TEXT);
        CREATE TABLE participants (participant_id TEXT, display_name TEXT, sport TEXT);
        """
    )
    connection.commit()
    connection.close()


def test_manifest_verification_rejects_tampered_snapshot(tmp_path):
    source = tmp_path / "source.sqlite"
    _source_db(source)
    snapshot = tmp_path / "snapshot.sqlite"
    create_snapshot(source, snapshot, min_free_bytes=0)
    with snapshot.open("ab") as handle:
        handle.write(b"tamper")
    with pytest.raises(ValueError, match="size|SHA-256"):
        verify_snapshot_manifest(snapshot)


def test_safe_export_cli_requires_snapshot_manifest(tmp_path):
    database = tmp_path / "ordinary.sqlite"
    _source_db(database)
    with pytest.raises(FileNotFoundError, match="snapshot manifest"):
        main(["--db", str(database), "--output", str(tmp_path / "matches.csv")])


def test_safe_export_cli_accepts_verified_snapshot(tmp_path, capsys):
    source = tmp_path / "production-source.sqlite"
    _source_db(source)
    snapshot = tmp_path / "research-snapshot.sqlite"
    create_snapshot(source, snapshot, min_free_bytes=0)
    output = tmp_path / "matches.csv"

    assert main(["--db", str(snapshot), "--output", str(output)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["rows_exported"] == 0
    assert payload["snapshot_manifest_sha256"] == verify_snapshot_manifest(snapshot)["snapshot_sha256"]
    assert output.is_file()
