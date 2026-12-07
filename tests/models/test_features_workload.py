from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from betdash.data.sackmann import ensure_sackmann_tables
from betdash.db.repository import Repository
from betdash.models.features import build_features
from betdash.normalize.models import CanonicalEvent
from betdash.results.ingest import ResultRow

START = datetime(2026, 2, 15, 12, 0, tzinfo=timezone.utc)


def _event() -> CanonicalEvent:
    return CanonicalEvent(
        event_uid="e-workload",
        sport="tennis",
        league="ATP",
        participant_ids=("p1", "p2"),
        start_at=START,
        mapping_confidence=0.99,
    )


def _save(repo: Repository, uid: str, a: str, b: str, date: str, score: str) -> None:
    repo.save_result(
        uid,
        ResultRow(participant_a=a, participant_b=b, date=date, score=score, league="ATP"),
    )


def _seed_results(repo: Repository) -> None:
    # p1: W (5d), W (7d), L (10d), W (21d), L (45d)
    _save(repo, "m1", "p1", "x1", "2026-02-10", "2-0")
    _save(repo, "m2", "p1", "x2", "2026-02-08", "2-0")
    _save(repo, "m3", "p1", "x3", "2026-02-05", "0-2")
    _save(repo, "m4", "p1", "x4", "2026-01-25", "2-0")
    _save(repo, "m5", "p1", "x5", "2026-01-01", "0-2")
    # p2: L (6d), L (14d), W (30d)
    _save(repo, "m6", "p2", "y1", "2026-02-09", "0-2")
    _save(repo, "m7", "p2", "y2", "2026-02-01", "0-2")
    _save(repo, "m8", "p2", "y3", "2026-01-16", "2-0")


def test_workload_windows_and_streaks_use_only_past_matches(tmp_path):
    repo = Repository(str(tmp_path / "workload.sqlite"))
    _seed_results(repo)

    features = build_features(_event(), repo, include_sackmann=False)

    assert features["p1_matches_7d"] == 2.0
    assert features["p1_matches_14d"] == 3.0
    assert features["p2_matches_7d"] == 1.0
    assert features["p2_matches_14d"] == 2.0
    assert features["p1_win_streak"] == 2.0
    assert features["p1_loss_streak"] == 0.0
    assert features["p2_win_streak"] == 0.0
    assert features["p2_loss_streak"] == 2.0


def test_workload_features_ignore_matches_on_or_after_the_decision_day(tmp_path):
    repo = Repository(str(tmp_path / "workload_asof.sqlite"))
    _seed_results(repo)
    # A match on the event day is future information and must not count.
    _save(repo, "m-future", "p1", "z1", "2026-02-15", "2-0")

    features = build_features(_event(), repo, include_sackmann=False)

    assert features["p1_matches_7d"] == 2.0
    assert features["p1_win_streak"] == 2.0


def _seed_rank_history(repo: Repository, rows: list[tuple[str, str, str, int | None, int | None]]):
    conn = sqlite3.connect(repo.path)
    try:
        ensure_sackmann_tables(conn)
        for index, (date, winner, loser, w_rank, l_rank) in enumerate(rows, start=1):
            conn.execute(
                """
                INSERT INTO sackmann_matches(
                    tour, tourney_id, tourney_name, surface, tourney_date, match_num,
                    winner_id, winner_name, loser_id, loser_name, score, best_of,
                    winner_rank, loser_rank
                ) VALUES ('atp', ?, 'Test', 'Hard', ?, ?, ?, ?, ?, ?, '6-4 6-4', 5, ?, ?)
                """,
                (f"t{index}", date, index, index, winner, 200 + index, loser, w_rank, l_rank),
            )
        conn.commit()
    finally:
        conn.close()


def _rank_event() -> CanonicalEvent:
    return CanonicalEvent(
        event_uid="e-rank",
        sport="tennis",
        league="ATP",
        participant_ids=("name:Alice Smith", "name:Bob Jones"),
        start_at=datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc),
        mapping_confidence=0.99,
    )


def test_rank_delta_30d_compares_against_rank_history(tmp_path):
    repo = Repository(str(tmp_path / "rank.sqlite"))
    _seed_rank_history(
        repo,
        [
            # Older than 30 days: this is the "rank 30 days ago" anchor (100).
            ("20251215", "Alice Smith", "Carol White", 100, 120),
            # 40 days before the event: still the anchor, more recent (80).
            ("20260120", "Alice Smith", "Dana Green", 80, 90),
            # 9 days before the event: current rank only (60).
            ("20260220", "Eve Black", "Alice Smith", 30, 60),
        ],
    )

    features = build_features(_rank_event(), repo)

    assert features["p1_rank"] == 60.0
    assert features["p1_rank_delta_30d"] == 20.0  # 80 -> 60 means improved
    assert features["best_of"] == 5.0


def test_rank_delta_30d_is_zero_without_rank_history(tmp_path):
    repo = Repository(str(tmp_path / "rank_short.sqlite"))
    _seed_rank_history(repo, [("20260220", "Alice Smith", "Bob Jones", 60, 70)])

    features = build_features(_rank_event(), repo)

    assert features["p1_rank_delta_30d"] == 0.0
    assert features["p2_rank_delta_30d"] == 0.0
