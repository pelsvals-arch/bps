from __future__ import annotations

from _sqlite import sqlite_connection
from betdash.db.repository import Repository

NEW_COLUMNS = {
    "raw_model_prob",
    "market_prob",
    "market_coverage",
    "market_observed_at",
}


def _create_legacy_database(path) -> None:
    with sqlite_connection(path) as connection:
        connection.execute(
            """
            CREATE TABLE predictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prediction_id TEXT UNIQUE,
                model_run_id TEXT,
                event_uid TEXT NOT NULL,
                market TEXT NOT NULL,
                outcome TEXT NOT NULL,
                line REAL,
                model_prob REAL NOT NULL,
                odds_decimal REAL,
                bookmaker TEXT,
                observed_at TEXT NOT NULL,
                decision_observed_at TEXT,
                event_start_at TEXT,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                closing_odds REAL,
                clv REAL,
                actual_outcome INTEGER,
                settled_at TEXT
            )
            """
        )
        connection.execute(
            """
            INSERT INTO predictions (
                prediction_id, model_run_id, event_uid, market, outcome,
                model_prob, odds_decimal, observed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("p1", "r-legacy", "e1", "match_winner", "p1", 0.58, 2.0, "2026-01-01T11:00:00Z"),
        )


def test_prediction_provenance_roundtrip(tmp_path):
    repo = Repository(str(tmp_path / "p.sqlite"))
    assert (
        repo.save_predictions(
            [
                {
                    "model_run_id": "r1",
                    "event_uid": "e1",
                    "market": "match_winner",
                    "outcome": "p1",
                    "model_prob": 0.58,
                    "raw_model_prob": 0.62,
                    "market_prob": 0.56,
                    "market_coverage": 2,
                    "market_observed_at": "2026-01-01T10:00:00+00:00",
                    "odds_decimal": 2.0,
                    "observed_at": "2026-01-01T11:00:00+00:00",
                }
            ]
        )
        == 1
    )
    with repo.connection() as conn:
        row = conn.execute(
            "SELECT raw_model_prob, market_prob, market_coverage, market_observed_at "
            "FROM predictions WHERE model_run_id = 'r1'"
        ).fetchone()
    assert (row["raw_model_prob"], row["market_prob"], row["market_coverage"]) == (0.62, 0.56, 2)
    assert row["market_observed_at"] == "2026-01-01T10:00:00+00:00"


def test_prediction_provenance_migration_preserves_rows(tmp_path):
    db = tmp_path / "legacy.sqlite"
    _create_legacy_database(db)

    repo = Repository(str(db))
    with repo.connection() as conn:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(predictions)")}
        row = conn.execute(
            "SELECT prediction_id, model_prob FROM predictions WHERE prediction_id = 'p1'"
        ).fetchone()
    assert NEW_COLUMNS <= columns
    assert row["prediction_id"] == "p1"
    assert row["model_prob"] == 0.58
