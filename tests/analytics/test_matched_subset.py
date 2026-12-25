from __future__ import annotations

from datetime import UTC, datetime, timedelta

from betdash.analytics.matched_subset import build_matched_subset
from betdash.db.repository import Repository


def _seed_pair(
    repo: Repository,
    *,
    uid: str = "e1",
    coverage: int = 2,
    odds_p1: float = 1.8,
    odds_p2: float = 2.2,
    observed_at: str | None = None,
) -> None:
    now = datetime.now(UTC)
    start = now - timedelta(hours=12)
    observed = observed_at or (start - timedelta(hours=1)).isoformat(timespec="seconds")
    from betdash.normalize.models import CanonicalEvent

    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid=uid,
            sport="tennis",
            league="ATP",
            participant_ids=("p1", "p2"),
            start_at=start,
            mapping_confidence=0.99,
        )
    )
    repo.save_result(
        uid,
        __import__("betdash.results.ingest", fromlist=["ResultRow"]).ResultRow(
            participant_a="p1",
            participant_b="p2",
            date=start.date().isoformat(),
            score="2-0",
            league="ATP",
        ),
    )
    repo.save_predictions(
        [
            {
                "prediction_id": f"{uid}-p1",
                "model_run_id": "run-1",
                "event_uid": uid,
                "market": "match_winner",
                "outcome": "p1",
                "model_prob": 0.55,
                "odds_decimal": odds_p1,
                "market_prob": 1.0 / odds_p1,
                "market_coverage": coverage,
                "observed_at": observed,
                "event_start_at": start.isoformat(),
            },
            {
                "prediction_id": f"{uid}-p2",
                "model_run_id": "run-1",
                "event_uid": uid,
                "market": "match_winner",
                "outcome": "p2",
                "model_prob": 0.45,
                "odds_decimal": odds_p2,
                "market_prob": 1.0 / odds_p2,
                "market_coverage": coverage,
                "observed_at": observed,
                "event_start_at": start.isoformat(),
            },
        ]
    )
    with repo.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO prediction_result_links(prediction_event_uid,result_event_uid,confidence) VALUES (?,?,?)",
            (uid, uid, 1.0),
        )
        conn.executemany(
            "INSERT OR REPLACE INTO prediction_outcomes"
            "(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,actual,brier,log_loss,clv,settled_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    f"{uid}-p1",
                    uid,
                    "match_winner",
                    "p1",
                    0.55,
                    odds_p1,
                    1,
                    0.2025,
                    0.5978,
                    0.01,
                    now.isoformat(),
                ),
                (
                    f"{uid}-p2",
                    uid,
                    "match_winner",
                    "p2",
                    0.45,
                    odds_p2,
                    0,
                    0.2025,
                    0.5978,
                    0.01,
                    now.isoformat(),
                ),
            ],
        )
        conn.commit()


def test_complete_pair_enters_matched_subset(tmp_path):
    repo = Repository(str(tmp_path / "t.sqlite"))
    _seed_pair(repo)

    subset = build_matched_subset(repo, holdout_days=60)

    assert subset["matched_matches"] == 1
    assert subset["matched_pairs"] == 2
    assert subset["excluded_by_reason"] == {}


def test_incomplete_pair_is_excluded(tmp_path):
    repo = Repository(str(tmp_path / "t.sqlite"))
    _seed_pair(repo)
    with repo.connection() as conn:
        conn.execute("DELETE FROM predictions WHERE outcome='p2' ")
        conn.commit()

    subset = build_matched_subset(repo, holdout_days=60)

    assert subset["matched_matches"] == 0
    assert subset["excluded_by_reason"]["incomplete_pair"] == 1


def test_missing_link_is_excluded(tmp_path):
    repo = Repository(str(tmp_path / "t.sqlite"))
    _seed_pair(repo)
    with repo.connection() as conn:
        conn.execute("DELETE FROM prediction_result_links")
        conn.commit()

    subset = build_matched_subset(repo, holdout_days=60)

    assert subset["matched_matches"] == 0
    assert subset["excluded_by_reason"]["no_result_link"] == 1


def test_ambiguous_link_is_excluded(tmp_path):
    repo = Repository(str(tmp_path / "t.sqlite"))
    _seed_pair(repo)
    with repo.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO prediction_result_links(prediction_event_uid,result_event_uid,confidence) VALUES ('e1','other',0.2)"
        )
        conn.commit()

    subset = build_matched_subset(repo, holdout_days=60)

    assert subset["matched_matches"] == 0
    assert subset["excluded_by_reason"]["ambiguous_link"] == 1


def test_low_coverage_and_implausible_odds_are_excluded(tmp_path):
    repo = Repository(str(tmp_path / "t.sqlite"))
    _seed_pair(repo, uid="e1", coverage=1)

    subset = build_matched_subset(repo, holdout_days=60)

    assert subset["excluded_by_reason"]["market_coverage_below_2"] == 1


def test_implausible_odds_are_excluded(tmp_path):
    repo = Repository(str(tmp_path / "t.sqlite"))
    _seed_pair(repo, uid="e1", odds_p1=1.01, odds_p2=1.01)

    subset = build_matched_subset(repo, holdout_days=60)

    assert subset["excluded_by_reason"]["implausible_market"] == 1


def test_not_pre_match_is_excluded(tmp_path):
    repo = Repository(str(tmp_path / "t.sqlite"))
    start = datetime.now(UTC) - timedelta(hours=12)
    _seed_pair(repo, observed_at=(start + timedelta(hours=1)).isoformat(timespec="seconds"))

    subset = build_matched_subset(repo, holdout_days=60)

    assert subset["matched_matches"] == 0
    assert subset["excluded_by_reason"]["not_pre_match"] == 1
