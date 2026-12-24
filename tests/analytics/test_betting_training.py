from __future__ import annotations

from datetime import UTC, datetime, timedelta

from betdash.analytics.betting_training import betting_training_gate, matched_subset_report


def _rows(nmatches: int, *, model_edge: bool = True, clv: float = 0.01):
    rows = []
    now = datetime.now(UTC)
    for i in range(nmatches):
        start = now - timedelta(days=30) + timedelta(hours=i)
        actual = 1 if i % 2 == 0 else 0
        model_p1 = 0.9 if actual == 1 else 0.1
        market_p1 = 0.5
        if not model_edge:
            model_p1 = market_p1
        rows.extend(
            [
                {
                    "event_uid": f"e{i}",
                    "outcome": "p1",
                    "actual": actual,
                    "model_prob": model_p1,
                    "market_prob": market_p1,
                    "market_coverage": 2,
                    "clv": clv,
                    "event_start_at": start.isoformat(),
                    "odds_decimal": 2.0,
                },
                {
                    "event_uid": f"e{i}",
                    "outcome": "p2",
                    "actual": 1 - actual,
                    "model_prob": 1.0 - model_p1,
                    "market_prob": 0.5,
                    "market_coverage": 2,
                    "clv": clv,
                    "event_start_at": start.isoformat(),
                    "odds_decimal": 2.0,
                },
            ]
        )
    return rows


def test_gate_go_candidate_for_clear_edge_and_sample_size():
    rows = _rows(500)
    report = matched_subset_report(
        repo=None,
        rows=rows,
        excluded_by_reason={},
        holdout_days=60,
    )

    assert report["matched_matches"] == 500
    assert report["matched_pairs"] == 1000
    assert report["gate"] == "GO_CANDIDATE"
    assert report["gate_reasons"] == []


def test_gate_no_go_below_match_minimum():
    report = matched_subset_report(
        repo=None, rows=_rows(499), excluded_by_reason={}, holdout_days=60
    )

    assert report["gate"] == "NO_GO"
    assert "matched_matches_below_minimum" in report["gate_reasons"]


def test_gate_no_go_below_cluster_minimum():
    report = matched_subset_report(
        repo=None, rows=_rows(99), excluded_by_reason={}, holdout_days=60
    )

    assert report["gate"] == "NO_GO"
    assert "matched_match_clusters_below_minimum" in report["gate_reasons"]


def test_gate_no_go_when_model_does_not_beat_market():
    report = matched_subset_report(
        repo=None, rows=_rows(500, model_edge=False), excluded_by_reason={}, holdout_days=60
    )

    assert report["gate"] == "NO_GO"
    assert "model_not_beating_market_log_loss" in report["gate_reasons"]
    assert "bootstrap_ci_does_not_exclude_zero" in report["gate_reasons"]


def test_gate_no_go_negative_clv():
    report = matched_subset_report(
        repo=None, rows=_rows(500, clv=-0.01), excluded_by_reason={}, holdout_days=60
    )

    assert report["gate"] == "NO_GO"
    assert "settled_clv_not_positive" in report["gate_reasons"]


def test_betting_training_gate_empty_returns_no_go():
    gate = betting_training_gate(
        {
            "matched_matches": 0,
            "matched_pairs": 0,
            "cluster_count": 0,
            "model": {"log_loss": None},
            "market": {"log_loss": None},
            "bootstrap": {"favors_model": {"log_loss": False}},
            "settled_clv": {"match_winner": {"n": 0, "avg_clv": None}},
        }
    )

    assert gate["gate"] == "NO_GO"
    assert "matched_matches_below_minimum" in gate["gate_reasons"]
