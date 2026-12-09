import sqlite3

from betdash.data.sackmann import _as_int, ensure_sackmann_tables, ingest_sackmann_matches
from betdash.db.repository import Repository


def test_int_conversion_returns_none_for_unparseable_text():
    assert _as_int(" 12 ") == 12
    assert _as_int("oops") is None
    assert _as_int("NA") is None


def test_ensure_tables_adds_rank_columns_to_an_old_schema(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "CREATE TABLE sackmann_matches "
            "(tourney_date TEXT, winner_id INTEGER, loser_id INTEGER)"
        )
        ensure_sackmann_tables(conn)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(sackmann_matches)")}
    finally:
        conn.close()

    assert {"winner_rank", "winner_rank_points", "loser_rank", "loser_rank_points"} <= columns


def test_ingest_skips_csv_without_data_rows(tmp_path):
    repo = Repository(str(tmp_path / "empty.db"))
    csv_path = tmp_path / "atp_matches_empty.csv"
    csv_path.write_text("winner_name,loser_name,score\n", encoding="utf-8")

    assert ingest_sackmann_matches(repo, [csv_path], tour="atp") == 0
