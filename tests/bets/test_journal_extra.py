from __future__ import annotations

from datetime import datetime, timezone

import pytest

from betdash.bets.errors import RiskBlocked
from betdash.bets.journal import DEFAULT_EFFECTIVE_SAMPLES, BetJournal
from betdash.db.repository import Repository


def _setup(tmp_path) -> tuple[BetJournal, Repository]:
    repo = Repository(str(tmp_path / "journal_extra.sqlite"))
    now = datetime.now(timezone.utc).isoformat()
    with repo.connection() as conn:
        conn.execute("UPDATE bankroll SET amount=?, updated_at=? WHERE id=1", (100.0, now))
        conn.execute(
            """
            INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence,market_close_at)
            VALUES ('e1','tennis','ATP','["p1","p2"]',?,1.0,NULL)
            """,
            (now,),
        )
        conn.execute(
            """
            INSERT INTO predictions(prediction_id,event_uid,market,outcome,bookmaker,model_prob,
                                    market_prob,odds_decimal,observed_at,created_at)
            VALUES ('p1','e1','match_winner','p1','pari',0.6,0.45,2.0,?,?)
            """,
            (now, now),
        )
        conn.commit()
    repo.adapter_health(
        bookmaker="pari",
        status="ok",
        last_success=now,
        error_count=0,
        adapter_version="v1",
    )
    return BetJournal(repo), repo


def _insert_model_run(repo: Repository, metrics_json: str) -> None:
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO model_runs(run_id, features_version, created_at, metrics_json) "
            "VALUES ('r1','v1','2026-01-01T00:00:00+00:00',?)",
            (metrics_json,),
        )
        conn.commit()


def test_recommendation_as_dict_exposes_all_fields(tmp_path):
    journal, _ = _setup(tmp_path)

    rec = journal.recommend(0.6, 2.0, market_prob=0.45, effective_samples=10_000)
    data = rec.as_dict()

    assert data["accepted"] is True
    assert data["reasons"] == ("accepted",)
    assert data["stake"] == pytest.approx(rec.stake)
    assert data["odds_decimal"] == 2.0
    assert data["model_prob"] == 0.6
    assert data["effective_samples"] == 10_000.0


@pytest.mark.parametrize(
    ("metrics_json", "expected"),
    [
        ('{"oof_samples": 500}', 500.0),
        ('{"oof_samples": null, "samples": "250"}', 250.0),
        ('{"oof_samples": "bad", "samples": 42}', 42.0),
        ('{"oof_samples": "bad", "samples": "nan"}', DEFAULT_EFFECTIVE_SAMPLES),
        ('{"samples": 0}', DEFAULT_EFFECTIVE_SAMPLES),
        ("{}", DEFAULT_EFFECTIVE_SAMPLES),
    ],
)
def test_effective_samples_reads_latest_model_run(tmp_path, metrics_json, expected):
    journal, repo = _setup(tmp_path)
    _insert_model_run(repo, metrics_json)

    assert journal._effective_samples() == pytest.approx(expected)


def test_effective_samples_falls_back_when_model_runs_fail(tmp_path, monkeypatch):
    journal, repo = _setup(tmp_path)

    def boom(limit: int = 1) -> list[dict[str, object]]:
        raise RuntimeError("db gone")

    monkeypatch.setattr(repo, "model_runs", boom)

    assert journal._effective_samples() == DEFAULT_EFFECTIVE_SAMPLES


def test_event_exposure_is_zero_without_event_uid(tmp_path):
    journal, _ = _setup(tmp_path)

    assert journal._event_exposure("") == 0.0


@pytest.mark.parametrize("odds", [1.0, 0.5, float("inf"), float("nan")])
def test_recommend_rejects_invalid_odds(tmp_path, odds):
    journal, _ = _setup(tmp_path)

    with pytest.raises(ValueError, match="odds"):
        journal.recommend(0.6, odds)


@pytest.mark.parametrize("prob", [0.0, 1.0, -0.1, float("nan"), float("inf")])
def test_recommend_rejects_invalid_model_prob(tmp_path, prob):
    journal, _ = _setup(tmp_path)

    with pytest.raises(ValueError, match="model_prob"):
        journal.recommend(prob, 2.0)


def test_recommend_uses_single_market_odds_without_outcome(tmp_path):
    journal, _ = _setup(tmp_path)

    rec = journal.recommend(0.6, 2.0, market_odds={"p1": 2.0}, effective_samples=10_000)

    # A lone price de-vigs to certainty: the single outcome absorbs the whole book.
    assert rec.market_prob == pytest.approx(1.0 - 1e-6)
    assert not rec.accepted


@pytest.mark.parametrize("samples", [0.0, -5.0, float("nan"), float("inf")])
def test_recommend_falls_back_to_default_samples(tmp_path, samples):
    journal, _ = _setup(tmp_path)

    rec = journal.recommend(0.6, 2.0, market_prob=0.45, effective_samples=samples)

    assert rec.effective_samples == DEFAULT_EFFECTIVE_SAMPLES


def test_recommend_reports_missing_bankroll(tmp_path):
    journal, _ = _setup(tmp_path)

    rec = journal.recommend(0.6, 2.0, market_prob=0.45, effective_samples=10_000, bankroll=0.0)

    assert not rec.accepted
    assert rec.reasons == ("no_bankroll",)
    assert rec.stake == 0.0


def test_recommend_reports_negative_kelly(tmp_path):
    journal, _ = _setup(tmp_path)

    rec = journal.recommend(0.35, 2.0, market_prob=0.30, effective_samples=10_000)

    assert rec.kelly_full < 0.0
    assert "negative_kelly" in rec.reasons
    assert rec.stake == 0.0


def test_recommend_for_prediction_missing_id(tmp_path):
    journal, _ = _setup(tmp_path)

    with pytest.raises(ValueError, match="not found"):
        journal.recommend_for_prediction("missing")


def test_recommend_for_prediction_without_odds(tmp_path):
    journal, repo = _setup(tmp_path)
    now = datetime.now(timezone.utc).isoformat()
    with repo.connection() as conn:
        conn.execute(
            """
            INSERT INTO predictions(prediction_id,event_uid,market,outcome,bookmaker,model_prob,
                                    market_prob,odds_decimal,observed_at,created_at)
            VALUES ('p-no-odds','e1','match_winner','p1','pari',0.6,0.45,NULL,?,?)
            """,
            (now, now),
        )
        conn.commit()

    with pytest.raises(ValueError, match="no odds"):
        journal.recommend_for_prediction("p-no-odds")


def test_place_blocks_non_finite_stake_as_skipped_risk(tmp_path):
    journal, _ = _setup(tmp_path)

    with pytest.raises(RiskBlocked) as excinfo:
        journal.place("p1", stake=float("inf"), odds_taken=2.0)

    assert excinfo.value.decision.status == "skipped"
    assert "invalid_stake" in excinfo.value.decision.reasons
