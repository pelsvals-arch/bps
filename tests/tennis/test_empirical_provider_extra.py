from _sqlite import sqlite_connection
from betdash.data.sackmann import ensure_sackmann_tables
from betdash.db.repository import Repository
from betdash.tennis.empirical_provider import _as_int, sackmann_history_rows

P1 = "name:Novak Djokovic"
P2 = "name:Carlos Alcaraz"
TARGET = {"observed_at": "2023-12-01", "surface": "Hard", "best_of": 3}


def _seed(db_path, matches):
    with sqlite_connection(db_path) as conn:
        ensure_sackmann_tables(conn)
        for index, (winner, loser) in enumerate(matches, start=1):
            conn.execute(
                """
                INSERT INTO sackmann_matches (
                    tour, tourney_id, surface, tourney_level, round, tourney_date,
                    winner_name, loser_name, score, best_of, winner_rank, loser_rank
                ) VALUES ('atp', ?, 'Hard', 'A', 'R32', '20230101', ?, ?, '6-4 6-3', 3, 10, 20)
                """,
                (f"t{index}", winner, loser),
            )


def test_as_int_returns_none_for_unparseable_values():
    assert _as_int("7") == 7
    assert _as_int("oops") is None
    assert _as_int(None) is None


def test_history_rows_returns_empty_without_both_players(tmp_path):
    repo = Repository(str(tmp_path / "empty.db"))

    assert sackmann_history_rows(repo, "", P2, TARGET) == []


def test_history_rows_skips_matches_where_winner_is_neither_player(tmp_path):
    db = tmp_path / "other.db"
    _seed(db, [("Eve Black", "Novak Djokovic")])
    repo = Repository(str(db))

    assert sackmann_history_rows(repo, P1, P2, TARGET) == []
