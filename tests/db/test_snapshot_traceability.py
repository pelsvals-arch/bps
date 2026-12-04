from __future__ import annotations

from datetime import datetime, timezone

from _sqlite import sqlite_connection
from betdash.db.repository import Repository, Snapshot

NEW_COLUMNS = {
    "payload_hash",
    "market_version",
    "correction_type",
    "supersedes",
    "run_id",
}


def _create_legacy_database(path) -> None:
    with sqlite_connection(path) as connection:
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

    with sqlite_connection(db) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(odds_snapshots)")}
        row = connection.execute(
            "SELECT event_uid, payload_hash, market_version, correction_type, "
            "supersedes, run_id FROM odds_snapshots"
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
        supersedes=None,
        run_id="run-1",
    )

    assert repo.save_snapshots([row]) == 1
    loaded = repo.last_snapshots("e1")[0]
    assert loaded.payload_hash == "abc"
    assert loaded.market_version == "v1"
    assert loaded.correction_type is None
    assert loaded.supersedes is None
    assert loaded.run_id == "run-1"


def _create_pre_line_key_database(path) -> None:
    with sqlite_connection(path) as connection:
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
                is_live INTEGER NOT NULL DEFAULT 0 CHECK (is_live IN (0, 1))
            )
            """
        )


def test_legacy_database_gets_upsert_unique_index(tmp_path):
    db = tmp_path / "old.sqlite"
    _create_pre_line_key_database(db)
    repo = Repository(str(db))
    repo.last_snapshots("old")
    row = Snapshot(
        event_uid="old",
        bookmaker="Pari",
        market="m",
        outcome="p1",
        odds_decimal=2.0,
        observed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        source_event_id="src-old",
        adapter_version="v0",
    )
    with sqlite_connection(db) as connection:
        names = {r[1] for r in connection.execute("PRAGMA index_list(odds_snapshots)")}
    assert "idx_odds_snapshots_unique_key" in names
    assert repo.save_snapshots([row]) == 1
    assert repo.save_snapshots([row]) == 0


def test_legacy_database_with_duplicate_keys_migrates(tmp_path):
    db = tmp_path / "duplicates.sqlite"
    _create_pre_line_key_database(db)
    with sqlite_connection(db) as connection:
        connection.executemany(
            """
            INSERT INTO odds_snapshots (
                event_uid, bookmaker, market, outcome, odds_decimal,
                observed_at, adapter_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("dup", "Pari", "m", "p1", 2.0, "2026-01-01T00:00:00.000000+00:00", "v0"),
                ("dup", "Pari", "m", "p1", 2.1, "2026-01-01T00:00:00.000000+00:00", "v0"),
            ],
        )

    repo = Repository(str(db))
    repo.last_snapshots("dup")

    with sqlite_connection(db) as connection:
        names = {r[1] for r in connection.execute("PRAGMA index_list(odds_snapshots)")}
        rows = connection.execute(
            "SELECT id, odds_decimal FROM odds_snapshots WHERE event_uid = 'dup'"
        ).fetchall()
    assert "idx_odds_snapshots_unique_key" in names
    assert len(rows) == 1
    assert rows[0][1] == 2.0
    row = Snapshot(
        event_uid="dup",
        bookmaker="Pari",
        market="m",
        outcome="p1",
        odds_decimal=2.2,
        observed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        source_event_id="src-dup",
        adapter_version="v0",
    )
    assert repo.save_snapshots([row]) == 0
