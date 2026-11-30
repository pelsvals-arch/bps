from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from betdash.db.repository import Repository, Snapshot

NEW_COLUMNS = {
    "payload_hash",
    "market_version",
    "correction_type",
    "superseded_by",
    "run_id",
}


def _create_legacy_database(path) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE odds_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_uid TEXT NOT NULL,
                bookmaker TEXT NOT NULL,
                market TEXT NOT NULL,
                outcome TEXT NOT NULL,
                line REAL,
                odds_decimal REAL NOT NULL,
                observed_at TEXT NOT NULL,
                source_event_id TEXT,
                source_url TEXT,
                adapter_version TEXT NOT NULL,
                is_live INTEGER NOT NULL DEFAULT 0 CHECK (is_live IN (0, 1)),
                line_key REAL NOT NULL DEFAULT -1e308,
                UNIQUE (event_uid, bookmaker, market, outcome, line_key, observed_at, adapter_version)
            )
            """
        )
        connection.execute(
            """
            INSERT INTO odds_snapshots (
                event_uid, bookmaker, market, outcome, odds_decimal,
                observed_at, source_event_id, adapter_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("legacy", "Pari", "m", "p1", 2.0, "2026-01-01T00:00:00Z", "src-legacy", "v0"),
        )


def test_legacy_database_is_migrated_without_losing_rows(tmp_path):
    db = tmp_path / "legacy.sqlite"
    _create_legacy_database(db)

    repo = Repository(str(db))
    repo.last_snapshots("legacy")

    with sqlite3.connect(db) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(odds_snapshots)")}
        row = connection.execute(
            "SELECT event_uid, payload_hash, market_version, correction_type, "
            "superseded_by, run_id FROM odds_snapshots"
        ).fetchone()

    assert NEW_COLUMNS <= columns
    assert row is not None
    assert row[0] == "legacy"
    assert row[1:] == (None, None, None, None, None)


def test_snapshot_traceability_fields_roundtrip(tmp_path):
    repo = Repository(str(tmp_path / "bet.sqlite"))
    row = Snapshot(
        event_uid="e1",
        bookmaker="Pari",
        market="m",
        outcome="p1",
        odds_decimal=2.0,
        observed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        source_event_id="src-1",
        adapter_version="v1",
        payload_hash="abc",
        market_version="v1",
        correction_type=None,
        superseded_by=None,
        run_id="run-1",
    )

    assert repo.save_snapshots([row]) == 1
    loaded = repo.last_snapshots("e1")[0]
    assert loaded.payload_hash == "abc"
    assert loaded.market_version == "v1"
    assert loaded.correction_type is None
    assert loaded.superseded_by is None
    assert loaded.run_id == "run-1"
