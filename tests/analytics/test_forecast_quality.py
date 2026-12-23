import json
import math

import pytest

from betdash.analytics.forecast_quality import (
    _closing_pairs,
    _market_pairs,
    forecast_quality_report,
)
from betdash.db.repository import Repository, init_db


def _seed(db, *, both_odds=True):
    init_db(str(db))
    repo = Repository(str(db))
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (
                "q-pred",
                "tennis",
                "ATP",
                json.dumps(["name:Novak Djokovic", "name:Carlos Alcaraz"]),
                "2026-01-04T10:00:00Z",
                1.0,
            ),
        )
        conn.execute(
            "INSERT INTO results (event_uid,participant_a,participant_b,score,league,event_date,source) "
            "VALUES (?,?,?,?,?,?,?)",
            ("q-result", "Djokovic N.", "Alcaraz C.", "2-0", "ATP", "2026-01-04", "tennis-data"),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,clv) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                "q1",
                "q-pred",
                "match_winner",
                "p1",
                0.4,
                2.0 if both_odds else None,
                "2026-01-04T09:00:00Z",
                -0.02,
            ),
        )
        if both_odds:
            conn.execute(
                "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at) "
                "VALUES (?,?,?,?,?,?,?)",
                ("q2", "q-pred", "match_winner", "p2", 0.6, 2.0, "2026-01-04T09:00:00Z"),
            )
    return repo


def test_forecast_quality_report_scores_model_and_market(tmp_path):
    report = forecast_quality_report(_seed(tmp_path / "quality.db"))
    assert report["links"]["linked"] == 1
    assert report["settlement"]["settled"] == 2
    assert report["sample_type"] == "historical_settled_predictions_not_oof"
    assert "not out-of-sample" in report["warning"]
    assert report["model"]["n"] == 2
    # Result: Djokovic (canonical p1) beat Alcaraz (p2) 2-0 => p1 actual=1.
    # q1 predicted p1 with prob 0.4 (actual 1), q2 predicted p2 with prob 0.6 (actual 0).
    assert math.isclose(report["model"]["brier"], 0.36)
    assert report["market"]["n"] == 2
    assert math.isclose(report["market"]["brier_market"], 0.25)


def test_forecast_quality_report_compares_model_with_closing_line(tmp_path):
    repo = _seed(tmp_path / "closing.db")
    with repo.connection() as conn:
        conn.execute("UPDATE predictions SET closing_odds=3.0 WHERE prediction_id='q1'")
        conn.execute("UPDATE predictions SET closing_odds=1.4 WHERE prediction_id='q2'")

    report = forecast_quality_report(repo)

    closing = report["closing"]
    assert closing["n"] == 2
    # 3.0/1.4 -> fair p1=0.318, p2=0.682; model (0.4/0.6) is closer to the
    # actual result (p1 won), so it beats the closing line on log-loss.
    assert closing["beats_closing_log_loss"] is True
    assert closing["delta_log_loss"] > 0
    fair_p1 = (1.0 / 3.0) / (1.0 / 3.0 + 1.0 / 1.4)
    assert closing["log_loss_market"] == pytest.approx(-math.log(fair_p1), abs=1e-9)


def test_closing_pairs_skips_incomplete_and_implausible_quotes():
    rows = [
        # complete sane closing pair
        {
            "event_uid": "e1",
            "market": "match_winner",
            "outcome": "p1",
            "closing_odds": 1.8,
            "actual": 1,
            "model_prob": 0.6,
        },
        {
            "event_uid": "e1",
            "market": "match_winner",
            "outcome": "p2",
            "closing_odds": 2.2,
            "actual": 0,
            "model_prob": 0.4,
        },
        # one-sided closing quote
        {
            "event_uid": "e2",
            "market": "match_winner",
            "outcome": "p1",
            "closing_odds": 1.9,
            "actual": 1,
            "model_prob": 0.5,
        },
        # implausible (stale/mismatched) closing pair
        {
            "event_uid": "e3",
            "market": "match_winner",
            "outcome": "p1",
            "closing_odds": 2.5,
            "actual": 1,
            "model_prob": 0.5,
        },
        {
            "event_uid": "e3",
            "market": "match_winner",
            "outcome": "p2",
            "closing_odds": 2.5,
            "actual": 0,
            "model_prob": 0.5,
        },
    ]

    pairs = _closing_pairs(rows)

    assert len(pairs) == 2
    assert pairs[0][0] == pytest.approx(0.6)
    assert pairs[0][1] == pytest.approx(0.55)
    assert pairs[0][2] == 1


def test_forecast_quality_report_reports_coverage_by_market(tmp_path):
    report = forecast_quality_report(_seed(tmp_path / "coverage.db"))

    coverage = report["coverage"]["by_market"]["match_winner"]
    assert coverage["n_predictions"] == 2
    assert coverage["n_settled"] == 2
    assert coverage["settle_rate"] == 1.0
    assert coverage["clv_n"] == 1
    assert coverage["clv_avg"] == pytest.approx(-0.02)


def test_forecast_quality_report_excludes_incomplete_market_pairs(tmp_path):
    report = forecast_quality_report(_seed(tmp_path / "incomplete.db", both_odds=False))
    assert report["model"]["n"] == 1
    assert report["market"]["n"] == 0


def test_market_pairs_skips_invalid_rows_and_keeps_valid_pairs():
    rows = [
        # invalid odds on one side of the pair
        {"event_uid": "e1", "outcome": "p1", "odds_decimal": "bad", "actual": 1, "model_prob": 0.5},
        {"event_uid": "e1", "outcome": "p2", "odds_decimal": 2.0, "actual": 0, "model_prob": 0.5},
        # non-finite and too-small odds
        {"event_uid": "e2", "outcome": "p1", "odds_decimal": float("inf"), "actual": 1},
        {"event_uid": "e2", "outcome": "p2", "odds_decimal": 1.0, "actual": 0},
        # unusable actual values
        {"event_uid": "e3", "outcome": "p1", "odds_decimal": 2.0, "model_prob": 0.5},
        {
            "event_uid": "e3",
            "outcome": "p2",
            "odds_decimal": 2.0,
            "actual": "oops",
            "model_prob": 0.5,
        },
        # actual outside the settled range
        {"event_uid": "e4", "outcome": "p1", "odds_decimal": 2.0, "actual": 2, "model_prob": 0.5},
        {"event_uid": "e4", "outcome": "p2", "odds_decimal": 2.0, "actual": 5, "model_prob": 0.5},
        # a valid pair
        {"event_uid": "e5", "outcome": "p1", "odds_decimal": 2.0, "actual": 1, "model_prob": 0.6},
        {"event_uid": "e5", "outcome": "p2", "odds_decimal": 3.0, "actual": 0, "model_prob": 0.4},
    ]

    pairs = _market_pairs(rows)

    assert len(pairs) == 2
    assert pairs[0] == (pytest.approx(0.6), pytest.approx(0.6), 1)
    assert pairs[1][2] == 0


def test_forecast_quality_report_adds_by_year_breakdown(tmp_path):
    report = forecast_quality_report(_seed(tmp_path / "by_year.db"))

    assert set(report["by_year"]) == {"2026"}
    assert report["by_year"]["2026"]["n"] == 2
    assert math.isclose(report["by_year"]["2026"]["brier_market"], 0.25)


def test_forecast_quality_report_splits_clv_by_coverage(tmp_path):
    repo = _seed(tmp_path / "clv_cov.db")
    with repo.connection() as conn:
        conn.execute("UPDATE predictions SET market_coverage=3, clv=-0.01 WHERE prediction_id='q1'")
        conn.execute("UPDATE predictions SET market_coverage=1, clv=-0.05 WHERE prediction_id='q2'")
    report = forecast_quality_report(repo)

    by_cov = report["clv_by_coverage"]
    assert by_cov["coverage_ge_2"]["clv_n"] == 1
    assert by_cov["coverage_ge_2"]["clv_avg"] == pytest.approx(-0.01)
    assert by_cov["coverage_lt_2"]["clv_n"] == 1
    assert by_cov["coverage_lt_2"]["clv_avg"] == pytest.approx(-0.05)


def test_forecast_quality_report_excludes_neutral_fallback_rows(tmp_path):
    repo = _seed(tmp_path / "neutral.db")
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (
                "q-neutral",
                "tennis",
                "ATP",
                json.dumps(["name:Novak Djokovic", "name:Carlos Alcaraz"]),
                "2026-01-04T10:00:00Z",
                1.0,
            ),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,raw_model_prob,market_prob,market_coverage,observed_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            ("qn1", "q-neutral", "match_winner", "p1", 0.5, 0.5, None, 0, "2026-01-04T09:00:00Z"),
        )
        conn.execute(
            "INSERT INTO prediction_outcomes (prediction_id,event_uid,market,outcome,model_prob,actual,brier,log_loss,settled_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "qn1",
                "q-neutral",
                "match_winner",
                "p1",
                0.5,
                1,
                0.25,
                0.6931471805599453,
                "2026-01-05T00:00:00Z",
            ),
        )
    report = forecast_quality_report(repo)
    assert report["n_neutral_fallback"] >= 1
    assert report["n_scored"] == report["n_settled"] - report["n_neutral_fallback"]
    assert report["model"]["n"] == 2  # original seeded non-neutral rows only


def test_forecast_quality_report_separates_line_markets(tmp_path):
    db = tmp_path / "line_markets.db"
    init_db(str(db))
    repo = Repository(str(db))
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (
                "q-line",
                "tennis",
                "ATP",
                json.dumps(["name:Novak Djokovic", "name:Carlos Alcaraz"]),
                "2026-01-04T10:00:00Z",
                1.0,
            ),
        )
        for prediction_id, market, outcome, line, prob in (
            ("q-winner", "match_winner", "p1", None, 0.4),
            ("q-total", "total_games", "over", 20.5, 0.6),
        ):
            conn.execute(
                "INSERT INTO predictions (prediction_id,event_uid,market,outcome,line,model_prob,observed_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (prediction_id, "q-line", market, outcome, line, prob, "2026-01-04T09:00:00Z"),
            )
            conn.execute(
                "INSERT INTO prediction_outcomes (prediction_id,event_uid,market,outcome,model_prob,actual,brier,log_loss,settled_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    prediction_id,
                    "q-line",
                    market,
                    outcome,
                    prob,
                    1,
                    (prob - 1) ** 2,
                    -math.log(prob),
                    "2026-01-04T12:00:00Z",
                ),
            )

    report = forecast_quality_report(repo)

    assert report["model"]["n"] == 1
    assert set(report["by_market"]) == {"match_winner", "total_games"}
    assert report["by_market"]["total_games"]["n"] == 1
    assert report["n_settled"] == 2
