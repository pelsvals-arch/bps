import json
from datetime import datetime, timezone

import pytest
from typer.testing import CliRunner

from betdash.app.__main__ import app as app_module_app
from betdash.bets.signals import _observed_datetime, list_signals
from betdash.cli import app as console_app
from betdash.db.repository import Repository

ROWS = (
    (
        "old-observed",
        "e1",
        "match_winner",
        "p1",
        0.55,
        2.0,
        "2026-01-01T10:00:00+00:00",
        "2026-01-05T00:00:00+00:00",
    ),
    (
        "new-observed",
        "e2",
        "match_winner",
        "p2",
        0.60,
        2.0,
        "2026-01-04T10:00:00+00:00",
        "2026-01-02T00:00:00+00:00",
    ),
)


def _repo(tmp_path):
    repo = Repository(str(tmp_path / "signals.sqlite"))
    with repo.connection() as conn:
        conn.executemany(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ROWS,
        )
    return repo


def test_list_signals_orders_by_observed_at_and_uses_probability_edge(tmp_path):
    signals = list_signals(_repo(tmp_path))

    assert [s["prediction_id"] for s in signals] == ["new-observed", "old-observed"]
    assert signals[0]["edge_pct"] == 10.0
    assert signals[1]["edge_pct"] == 5.0


def test_list_signals_keeps_newest_observation_per_market_key(tmp_path):
    repo = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                "stale-duplicate",
                "e2",
                "match_winner",
                "p2",
                0.90,
                2.0,
                "2026-01-03T10:00:00+00:00",
                "2026-01-06T00:00:00+00:00",
            ),
        )

    signals = list_signals(repo)

    for_event = [s for s in signals if s["event"] == "e2"]
    assert len(for_event) == 1
    assert for_event[0]["prediction_id"] == "new-observed"


def test_both_cli_entry_points_return_the_same_signals(tmp_path, monkeypatch):
    db_path = str(tmp_path / "signals.sqlite")
    _repo(tmp_path)
    monkeypatch.setenv("DB_PATH", db_path)
    runner = CliRunner()

    from_module = runner.invoke(app_module_app, ["signals"])
    from_console = runner.invoke(console_app, ["signals"])

    assert from_module.exit_code == 0, from_module.output
    assert from_console.exit_code == 0, from_console.output
    expected = list_signals(Repository(db_path))
    assert json.loads(from_module.output) == expected
    assert json.loads(from_console.output) == expected


def _repo_with_provenance(tmp_path):
    repo = Repository(str(tmp_path / "edge.sqlite"))
    now = datetime.now(timezone.utc).isoformat()
    with repo.connection() as conn:
        conn.execute(
            """
            INSERT INTO predictions (
                prediction_id, model_run_id, event_uid, market, outcome,
                model_prob, odds_decimal, observed_at, created_at,
                raw_model_prob, market_prob, market_coverage, market_observed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "edge-1",
                "r1",
                "e-edge",
                "match_winner",
                "p1",
                0.58,
                2.0,
                now,
                now,
                0.62,
                0.56,
                2,
                now,
            ),
        )
    return repo


def test_signals_use_raw_model_probability(tmp_path):
    signals = list_signals(_repo_with_provenance(tmp_path))

    assert signals[0]["edge_pct"] == pytest.approx(6.0)
    assert signals[0]["edge_status"] == "ok"
    assert signals[0]["market_prob"] == pytest.approx(0.56)


def test_observed_datetime_handles_missing_and_bad_timestamps():
    assert _observed_datetime({"market_observed_at": None, "observed_at": None}) is None
    assert _observed_datetime({"market_observed_at": None, "observed_at": "garbage"}) is None
    assert _observed_datetime(
        {"market_observed_at": "2026-01-01T00:00:00Z", "observed_at": None}
    ) == datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_list_signals_skips_prices_at_or_below_one(tmp_path):
    repo = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                "short-odds",
                "e9",
                "match_winner",
                "p1",
                0.9,
                1.0,
                "2026-01-05T00:00:00+00:00",
                "2026-01-05T00:00:00+00:00",
            ),
        )

    signals = list_signals(repo)

    assert all(signal["prediction_id"] != "short-odds" for signal in signals)


def test_list_signals_respects_limit(tmp_path):
    signals = list_signals(_repo(tmp_path), limit=1)

    assert [s["prediction_id"] for s in signals] == ["new-observed"]


def test_list_signals_skips_stale_market_edges(tmp_path):
    repo = _repo_with_provenance(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            "UPDATE predictions SET market_observed_at='2026-01-01T00:00:00+00:00' "
            "WHERE prediction_id='edge-1'"
        )

    assert list_signals(repo) == []
