"""As-of leakage guard: a repository truncated at T must give identical features.

For an event that starts after the decision time T we build features twice:
once against the full repository and once against a byte-copy of it with every
history row after T deleted. Because build_features is only allowed to see
information available at T, both results must be equal.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from betdash.data.sackmann import ensure_sackmann_tables
from betdash.db.repository import Repository, Snapshot
from betdash.models.features import build_features
from betdash.normalize.models import CanonicalEvent
from betdash.results.ingest import ResultRow

T = datetime(2026, 2, 1, 12, 0, tzinfo=timezone.utc)
EVENT_START = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def _event() -> CanonicalEvent:
    return CanonicalEvent(
        event_uid="target",
        sport="tennis",
        league="ATP",
        participant_ids=("name:Alice Smith", "name:Bob Jones"),
        start_at=EVENT_START,
        mapping_confidence=0.99,
    )


def _seed(repo: Repository) -> None:
    repo.upsert_canonical_event(_event())
    repo.save_snapshots(
        [
            Snapshot("target", "book", "match_winner", "p1", 2.1, T - timedelta(days=1), "s", "v1"),
            Snapshot("target", "book", "match_winner", "p2", 1.8, T - timedelta(days=1), "s", "v1"),
            Snapshot("target", "book", "match_winner", "p1", 1.5, T + timedelta(days=9), "s", "v1"),
            Snapshot("target", "book", "match_winner", "p2", 3.0, T + timedelta(days=9), "s", "v1"),
        ]
    )
    # Results before and after the decision time, all before the event starts.
    repo.save_result(
        "r-old-1",
        ResultRow(
            participant_a="Alice Smith",
            participant_b="Bob Jones",
            date="2026-01-05",
            score="2-0",
            league="ATP",
        ),
    )
    repo.save_result(
        "r-old-2",
        ResultRow(
            participant_a="Alice Smith",
            participant_b="Bob Jones",
            date="2026-01-25",
            score="1-2",
            league="ATP",
        ),
    )
    repo.save_result(
        "r-future-1",
        ResultRow(
            participant_a="Alice Smith",
            participant_b="Bob Jones",
            date="2026-02-25",
            score="2-0",
            league="ATP",
        ),
    )
    repo.save_result(
        "r-future-2",
        ResultRow(
            participant_a="Alice Smith",
            participant_b="Bob Jones",
            date="2026-02-27",
            score="0-2",
            league="ATP",
        ),
    )

    conn = sqlite3.connect(repo.path)
    try:
        ensure_sackmann_tables(conn)
        rows = [
            # (tourney_date, winner, loser, best_of, winner_rank, loser_rank)
            ("20250601", "Alice Smith", "Carol White", 3, 50, 60),
            ("20251201", "Bob Jones", "Dan Brown", 3, 40, 70),
            ("20260210", "Alice Smith", "Bob Jones", 5, 10, 20),
        ]
        for index, (date, winner, loser, best_of, w_rank, l_rank) in enumerate(rows, start=1):
            conn.execute(
                """
                INSERT INTO sackmann_matches(
                    tour, tourney_id, tourney_name, surface, tourney_date, match_num,
                    winner_id, winner_name, loser_id, loser_name, score, best_of,
                    winner_rank, loser_rank
                ) VALUES ('atp', ?, 'Test', 'Hard', ?, ?, ?, ?, ?, ?, '6-4 6-4', ?, ?, ?)
                """,
                (
                    f"t{index}",
                    date,
                    index,
                    index,
                    winner,
                    100 + index,
                    loser,
                    best_of,
                    w_rank,
                    l_rank,
                ),
            )
        conn.commit()
    finally:
        conn.close()


def _truncated_copy(repo: Repository, tmp_path) -> Repository:
    """Copy the repository and delete every history row dated after T."""
    path = tmp_path / "truncated.sqlite"
    source = sqlite3.connect(repo.path)
    target = sqlite3.connect(path)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()

    conn = sqlite3.connect(path)
    try:
        cutoff_date = T.strftime("%Y-%m-%d")
        cutoff_day = T.strftime("%Y%m%d")
        conn.execute("DELETE FROM results WHERE substr(event_date, 1, 10) > ?", (cutoff_date,))
        conn.execute("DELETE FROM odds_snapshots WHERE observed_at > ?", (T.isoformat(),))
        conn.execute("DELETE FROM sackmann_matches WHERE tourney_date > ?", (cutoff_day,))
        conn.commit()
    finally:
        conn.close()
    return Repository(str(path))


def test_features_match_truncated_repository_at_decision_time(tmp_path):
    repo = Repository(str(tmp_path / "full.sqlite"))
    _seed(repo)
    truncated = _truncated_copy(repo, tmp_path)
    event = _event()

    full_features = build_features(event, repo, as_of=T)
    truncated_features = build_features(event, truncated, as_of=T)

    assert truncated_features == full_features


def test_truncation_removes_data_the_features_would_otherwise_use(tmp_path):
    """Guards the test above: without as_of, the two repositories must differ."""
    repo = Repository(str(tmp_path / "full.sqlite"))
    _seed(repo)
    truncated = _truncated_copy(repo, tmp_path)
    event = _event()

    full = build_features(event, repo)
    cut = build_features(event, truncated)

    # The newest results sit right before the event start, so they would feed
    # the workload windows if the as_of cutoff were ignored.
    assert full["p1_matches_7d"] > cut["p1_matches_7d"]
    assert full != cut


def test_sackmann_excludes_matches_from_tournaments_that_may_not_have_finished(tmp_path):
    from betdash.models.features import _tennis_sackmann_features

    repo = Repository(str(tmp_path / "sackmann.sqlite"))
    conn = sqlite3.connect(repo.path)
    try:
        ensure_sackmann_tables(conn)
        conn.execute(
            """
            INSERT INTO sackmann_matches(
                tour, tourney_id, tourney_name, surface, tourney_date, match_num,
                winner_id, winner_name, loser_id, loser_name, score, best_of
            ) VALUES ('atp', 'in-progress', 'Test', 'Hard', '20260314', 1,
                      1, 'Alice', 2, 'Bob', '6-4 6-4', 3)
            """
        )
        conn.commit()
    finally:
        conn.close()

    features = _tennis_sackmann_features(
        repo,
        "Alice",
        "Carol",
        datetime(2026, 3, 15, tzinfo=timezone.utc),
    )

    assert features["p1_matches_30"] == 0
