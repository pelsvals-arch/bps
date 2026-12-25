from __future__ import annotations

import importlib
import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from _sqlite import sqlite_connection
from betdash.analytics.prediction_outcomes import backfill_prediction_outcomes, prediction_outcomes
from betdash.db.repository import Repository

prediction_outcomes_module = importlib.import_module("betdash.analytics.prediction_outcomes")


def _seed(
    db_path,
    *,
    with_result=True,
    model_prob=0.5,
    result_a="Roger Federer",
    result_b="Novak Djokovic",
    score="6-4 6-4",
):
    repo = Repository(str(db_path))
    conn = sqlite3.connect(str(db_path))
    now = datetime(2026, 11, 27, 12, tzinfo=UTC).isoformat()
    conn.execute(
        "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence) VALUES(?,?,?,?,?,?)",
        ("e1", "tennis", "ATP", '["name:Novak Djokovic","name:Roger Federer"]', now, 1.0),
    )
    conn.execute(
        "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,clv) VALUES(?,?,?,?,?,?,?,?)",
        ("p1id", "e1", "match_winner", "p2", model_prob, 2.0, now, 0.1),
    )
    if with_result:
        conn.execute(
            "INSERT INTO results(event_uid,participant_a,participant_b,score,source) VALUES(?,?,?,?,?)",
            ("e1", result_a, result_b, score, "test"),
        )
    conn.commit()
    conn.close()
    return repo


def test_outcome_preserves_canonical_participant_order_with_resolver(monkeypatch):
    # Canonical order defines p1/p2. Results may arrive in swapped name order and
    # in a different spelling; resolver maps both to same identity.
    class FakeResolver:
        def resolve(self, name):
            mapping = {
                "gaal c": "corey gaal",
                "vuglar l": "luka vuglar",
                "вуглар л": "luka vuglar",
                "гаал к": "corey gaal",
            }
            canon = mapping.get(name)
            if canon is None:
                return None
            return SimpleNamespace(canonical_name=canon)

    monkeypatch.setattr(prediction_outcomes_module, "_resolver_for", lambda _repo: FakeResolver())
    row = {
        "participant_a": "Gaal C.",
        "participant_b": "Vuglar L.",
        "score": "7-5 6-2",
        "comment": "",
        "source": "te",
    }
    # p1 is Vuglar (lost), p2 is Gaal (won)
    outcome = prediction_outcomes_module._outcome(
        ["name:вуглар л", "name:гаал к"], row, FakeResolver(), {}
    )
    assert outcome == "p2"


def test_outcome_passes_result_comment_to_score_parser(monkeypatch):
    captured = {}

    def fake_parser(score, comment="", source=""):
        captured["score"] = score
        captured["comment"] = comment
        return "left"

    monkeypatch.setattr(prediction_outcomes_module, "winner_side_with_source_fallback", fake_parser)
    row = {
        "participant_a": "Roger Federer",
        "participant_b": "Novak Djokovic",
        "score": "",
        "comment": "RET",
    }

    outcome = prediction_outcomes_module._outcome(
        ["name:Novak Djokovic", "name:Roger Federer"], row
    )

    assert captured == {"score": "", "comment": "RET"}
    assert outcome in {"p1", "p2"}


def _seed_line(
    db_path,
    *,
    market: str,
    outcome: str,
    line: float,
    score: str,
    model_prob: float = 0.6,
    result_a: str = "Roger Federer",
    result_b: str = "Novak Djokovic",
):
    repo = Repository(str(db_path))
    conn = sqlite3.connect(str(db_path))
    now = datetime(2026, 11, 27, 12, tzinfo=UTC).isoformat()
    conn.execute(
        "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence) VALUES(?,?,?,?,?,?)",
        ("e1", "tennis", "ATP", '["name:Novak Djokovic","name:Roger Federer"]', now, 1.0),
    )
    conn.execute(
        "INSERT INTO predictions(prediction_id,event_uid,market,outcome,line,model_prob,odds_decimal,observed_at,clv) VALUES(?,?,?,?,?,?,?,?,?)",
        ("p1id", "e1", market, outcome, line, model_prob, 2.0, now, 0.0),
    )
    conn.execute(
        "INSERT INTO results(event_uid,participant_a,participant_b,score,source) VALUES(?,?,?,?,?)",
        ("e1", result_a, result_b, score, "test"),
    )
    conn.commit()
    conn.close()
    return repo


@pytest.mark.parametrize(
    ("market", "outcome", "line", "score", "expected"),
    [
        ("total_games", "under", 22.5, "6-4 6-4", 1),
        ("total_games", "over", 22.5, "6-4 6-4", 0),
        ("total_games", "over", 19.5, "6-4 6-4", 1),
        # result_a is canonical p2 here, so the left score belongs to p2.
        ("game_handicap", "p2", -3.5, "6-4 6-4", 1),
        ("game_handicap", "p1", -3.5, "6-4 6-4", 0),
        ("game_handicap", "p1", 3.5, "6-4 6-4", 0),
    ],
)
def test_prediction_outcome_settles_line_markets(tmp_path, market, outcome, line, score, expected):
    repo = _seed_line(
        tmp_path / f"{market}-{outcome}.db",
        market=market,
        outcome=outcome,
        line=line,
        score=score,
    )

    report = backfill_prediction_outcomes(repo)
    rows = prediction_outcomes(repo)

    assert report["settled"] == 1
    assert rows[0]["market"] == market
    assert rows[0]["actual"] == expected


def test_prediction_outcome_skips_push(tmp_path):
    repo = _seed_line(
        tmp_path / "push.db", market="total_games", outcome="over", line=20.0, score="6-4 6-4"
    )

    report = backfill_prediction_outcomes(repo)

    assert report["skipped"] == 1
    assert prediction_outcomes(repo) == []


def test_prediction_outcome_skips_unreliable_line_totals(tmp_path):
    repo = _seed_line(
        tmp_path / "retired.db",
        market="total_games",
        outcome="over",
        line=10.5,
        score="6-4 3-2 RET",
    )

    report = backfill_prediction_outcomes(repo)

    assert report["skipped"] == 1
    assert prediction_outcomes(repo) == []


def test_calibration_drift_ignores_line_market_outcomes(tmp_path):
    db_path = tmp_path / "drift.db"
    repo = Repository(str(db_path))
    conn = sqlite3.connect(str(db_path))
    now = datetime.now(UTC).isoformat()
    for market, prob, actual in (("match_winner", 0.5, 1), ("total_games", 0.99, 0)):
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,model_prob,actual,brier,log_loss,settled_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (f"{market}-id", "e1", market, "over", prob, actual, (prob - actual) ** 2, 1.0, now),
        )
    conn.commit()
    conn.close()

    from betdash.app.worker import calibration_drift_report

    report = calibration_drift_report(repo)

    assert report["n_recent"] == 1


def test_prediction_outcome_uses_canonical_order(tmp_path):
    repo = _seed(tmp_path / "canonical.db")

    report = backfill_prediction_outcomes(repo)
    rows = prediction_outcomes(repo)

    assert report["settled"] == 1
    assert len(rows) == 1
    assert rows[0]["actual"] == 1
    assert rows[0]["brier"] == pytest.approx(0.25)
    assert rows[0]["log_loss"] == pytest.approx(0.693147, abs=1e-5)


def test_prediction_outcome_ignores_missing_results(tmp_path):
    repo = _seed(tmp_path / "missing.db", with_result=False)

    report = backfill_prediction_outcomes(repo)

    assert report["skipped"] == 1
    assert prediction_outcomes(repo) == []


def test_prediction_outcomes_are_idempotent(tmp_path):
    repo = _seed(tmp_path / "idem.db")

    assert backfill_prediction_outcomes(repo)["settled"] == 1
    assert backfill_prediction_outcomes(repo)["settled"] == 1
    assert len(prediction_outcomes(repo)) == 1


def test_prediction_outcome_uses_score_for_winner(tmp_path):
    repo = _seed(tmp_path / "score.db", result_a="Roger Federer", result_b="Novak Djokovic")

    backfill_prediction_outcomes(repo)

    assert prediction_outcomes(repo)[0]["actual"] == 1


def test_prediction_outcome_uses_score_to_pick_winner(tmp_path):
    repo = _seed(
        tmp_path / "score-reversed.db",
        result_a="Roger Federer",
        result_b="Novak Djokovic",
        score="4-6 4-6",
    )
    with repo._connect() as conn:
        conn.execute("UPDATE predictions SET outcome='p1' WHERE prediction_id='p1id'")

    backfill_prediction_outcomes(repo)

    assert prediction_outcomes(repo)[0]["actual"] == 1


def test_prediction_outcome_ignores_duplicate_results(tmp_path):
    repo = _seed(tmp_path / "dupes.db")
    with repo._connect() as conn:
        conn.execute(
            "INSERT INTO results(event_uid,participant_a,participant_b,score,source) VALUES(?,?,?,?,?)",
            ("e1", "Novak Djokovic", "Roger Federer", "6-4 6-4", "other"),
        )

    report = backfill_prediction_outcomes(repo)

    assert report["settled"] == 1
    assert len(prediction_outcomes(repo)) == 1


def test_prediction_outcome_clamps_certain_probabilities(tmp_path):
    repo = _seed(tmp_path / "certain.db", model_prob=1.0)

    backfill_prediction_outcomes(repo)

    assert prediction_outcomes(repo)[0]["log_loss"] < 30


def test_prediction_outcome_skips_malformed_rows(tmp_path):
    repo = _seed(tmp_path / "malformed.db")
    with repo._connect() as conn:
        conn.execute("UPDATE canonical_events SET participant_ids='not json' WHERE event_uid='e1'")

    assert backfill_prediction_outcomes(repo)["skipped"] == 1


def test_prediction_outcome_skips_non_list_participant_ids(tmp_path):
    repo = _seed(tmp_path / "non-list.db")
    with repo._connect() as conn:
        conn.execute("UPDATE canonical_events SET participant_ids='\"e1\"' WHERE event_uid='e1'")

    assert backfill_prediction_outcomes(repo)["skipped"] == 1


def test_outcome_returns_none_for_mismatched_participants():
    row = {
        "participant_a": "Someone Else",
        "participant_b": "Another Player",
        "score": "6-4 6-4",
        "source": "test",
    }

    assert prediction_outcomes_module._outcome(["name:A", "name:B"], row) is None


def test_outcome_handles_missing_comment_and_unparseable_score(monkeypatch):
    monkeypatch.setattr(
        prediction_outcomes_module, "winner_side_with_source_fallback", lambda *args: None
    )
    row = {
        "participant_a": "A",
        "participant_b": "B",
        "score": "",
        "source": "test",
    }

    assert prediction_outcomes_module._outcome(["name:A", "name:B"], row) is None


def test_safe_prob_rejects_unparseable_and_non_finite_values():
    assert prediction_outcomes_module._safe_prob("nope") is None
    assert prediction_outcomes_module._safe_prob(float("inf")) is None
    assert prediction_outcomes_module._safe_prob(0.5) == 0.5


def test_backfill_updates_prediction_actual_outcome(tmp_path):
    repo = _seed(tmp_path / "actual.db")

    backfill_prediction_outcomes(repo)

    with sqlite_connection(str(tmp_path / "actual.db")) as conn:
        row = conn.execute(
            "SELECT actual_outcome FROM predictions WHERE prediction_id='p1id'"
        ).fetchone()
    assert row is not None
    assert row[0] == 1


def test_prediction_outcome_settles_linked_cross_script_result(tmp_path):
    db_path = tmp_path / "linked.db"
    repo = Repository(str(db_path))
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS sackmann_matches (tour TEXT, winner_name TEXT, loser_name TEXT)"
    )
    conn.execute(
        "INSERT INTO sackmann_matches(tour,winner_name,loser_name) VALUES('ATP','Andrej Djokic','Nina Zabrdac')"
    )
    now = datetime(2026, 11, 27, 12, tzinfo=UTC).isoformat()
    conn.execute(
        "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence) VALUES(?,?,?,?,?,?)",
        ("e1", "tennis", "ATP", '["name:джокич а","name:забрдач н"]', now, 1.0),
    )
    conn.execute(
        "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,clv) VALUES(?,?,?,?,?,?,?,?)",
        ("p1id", "e1", "match_winner", "p2", 0.5, 2.0, now, 0.1),
    )
    conn.execute(
        "INSERT INTO results(event_uid,participant_a,participant_b,score,source,event_date) VALUES(?,?,?,?,?,?)",
        ("espn:1", "Andrej Djokic", "Nina Zabrdac", "6-4 6-4", "espn", "2026-11-27"),
    )
    conn.execute(
        "INSERT INTO prediction_result_links(prediction_event_uid,result_event_uid,confidence) VALUES(?,?,?)",
        ("e1", "espn:1", 0.9),
    )
    conn.commit()
    conn.close()

    report = backfill_prediction_outcomes(repo)
    rows = prediction_outcomes(repo)

    assert report["settled"] == 1
    assert len(rows) == 1
    assert rows[0]["actual"] == 0


def test_resolved_pid_falls_back_without_resolver_and_empty_keys():
    resolve_pid = prediction_outcomes_module._resolved_pid

    assert resolve_pid("", object(), {}) == ""
    assert resolve_pid("name:Roger Federer", None, {}) == "roger federer"


def test_resolved_pid_uses_cache_and_survives_resolver_errors():
    resolve_pid = prediction_outcomes_module._resolved_pid

    class Boom:
        def resolve(self, key):
            raise RuntimeError("nope")

    assert resolve_pid("джокич а", Boom(), {}) == "джокич а"

    class Counting:
        calls = 0

        def resolve(self, key):
            Counting.calls += 1
            return SimpleNamespace(canonical_name="Andrej Djokic")

    cache: dict[str, str] = {}
    assert resolve_pid("джокич а", Counting(), cache) == "andrej djokic"
    assert resolve_pid("джокич а", Counting(), cache) == "andrej djokic"
    assert Counting.calls == 1


def test_prediction_outcome_reports_missing_result_reason(tmp_path):
    repo = _seed(tmp_path / "reason-missing.db", with_result=False)

    report = backfill_prediction_outcomes(repo)

    assert report["skipped_by_reason"] == {"no_result": 1}
    assert report["skipped_by_market"] == {"match_winner": 1}


def test_prediction_outcome_reports_unreliable_score_reason(tmp_path):
    repo = _seed_line(
        tmp_path / "reason-retired.db",
        market="total_games",
        outcome="over",
        line=10.5,
        score="6-4 3-2 RET",
    )

    report = backfill_prediction_outcomes(repo)

    assert report["skipped_by_reason"] == {"unreliable_score": 1}
    assert report["skipped_by_market"] == {"total_games": 1}


def test_prediction_outcome_reports_unsupported_market_reason(tmp_path):
    repo = _seed_line(
        tmp_path / "reason-unsupported.db",
        market="set_handicap",
        outcome="p1",
        line=1.5,
        score="6-4 6-4",
    )

    report = backfill_prediction_outcomes(repo)

    assert report["skipped_by_reason"] == {"unsupported_market": 1}
    assert report["skipped_by_market"] == {"set_handicap": 1}


def test_prediction_outcome_reports_push_reason(tmp_path):
    repo = _seed_line(
        tmp_path / "reason-push.db",
        market="total_games",
        outcome="over",
        line=20.0,
        score="6-4 6-4",
    )

    report = backfill_prediction_outcomes(repo)

    assert report["skipped_by_reason"] == {"push": 1}


def test_prediction_outcome_reports_bad_participants_reason(tmp_path):
    repo = _seed(tmp_path / "reason-malformed.db")
    with repo._connect() as conn:
        conn.execute("UPDATE canonical_events SET participant_ids='not json' WHERE event_uid='e1'")

    report = backfill_prediction_outcomes(repo)

    assert report["skipped_by_reason"] == {"bad_participants": 1}


def test_outcome_rejects_unrelated_resolution():
    class UnrelatedResolver:
        def resolve(self, key):
            return SimpleNamespace(canonical_name=key + "_nope")

    row = {"participant_a": "A", "participant_b": "B", "score": "6-4 6-4"}

    assert (
        prediction_outcomes_module._outcome(["name:x", "name:y"], row, UnrelatedResolver(), {})
        is None
    )


def test_backfill_outcomes_commits_in_short_chunks(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "chunked.db"))
    conn = sqlite3.connect(str(tmp_path / "chunked.db"))
    now = datetime(2026, 11, 27, 12, tzinfo=UTC).isoformat()
    conn.execute(
        "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
        "VALUES(?,?,?,?,?,?)",
        ("e1", "tennis", "ATP", '["name:Novak Djokovic","name:Roger Federer"]', now, 1.0),
    )
    for index in range(5):
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,"
            "odds_decimal,observed_at,clv) VALUES(?,?,?,?,?,?,?,?)",
            (f"p{index}", "e1", "match_winner", "p2", 0.5, 2.0, now, 0.0),
        )
    conn.execute(
        "INSERT INTO results(event_uid,participant_a,participant_b,score,source) VALUES(?,?,?,?,?)",
        ("e1", "Roger Federer", "Novak Djokovic", "6-4 6-4", "test"),
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(prediction_outcomes_module, "_OUTCOME_COMMIT_CHUNK", 1)

    report = backfill_prediction_outcomes(repo)

    assert report["settled"] == 5
    assert len(prediction_outcomes(repo)) == 5
    # Re-running still re-settles every row (result corrections must propagate).
    assert backfill_prediction_outcomes(repo)["settled"] == 5


def test_participant_side_wrong_participant_count():
    row = {
        "participant_a": "Roger Federer",
        "participant_b": "Novak Djokovic",
        "score": "6-4 6-4",
        "source": "test",
    }
    assert prediction_outcomes_module._participant_side(["name:A"], row) is None


def test_participant_side_empty_participant_a():
    row = {
        "participant_a": "",
        "participant_b": "Novak Djokovic",
        "score": "6-4 6-4",
        "source": "test",
    }
    assert prediction_outcomes_module._participant_side(["name:A", "name:B"], row) is None


def test_participant_side_ambiguous_canonical():
    row = {
        "participant_a": "Roger Federer",
        "participant_b": "Roger Federer",
        "score": "6-4 6-4",
        "source": "test",
    }
    assert (
        prediction_outcomes_module._participant_side(
            ["name:Roger Federer", "name:Roger Federer"], row
        )
        is None
    )


def test_participant_side_resolver_comparison_fails():
    class WrongResolver:
        def resolve(self, key):
            return SimpleNamespace(canonical_name="canonical " + key)

    row = {
        "participant_a": "Some Other Player",
        "participant_b": "Another Player",
        "score": "6-4 6-4",
        "source": "test",
    }
    assert (
        prediction_outcomes_module._participant_side(
            ["name:Roger Federer", "name:Novak Djokovic"], row, WrongResolver(), {}
        )
        is None
    )


def test_line_actual_invalid_market():
    assert (
        prediction_outcomes_module._line_actual("set_handicap", 1.5, "p1", SimpleNamespace(), "p1")
        is None
    )


def test_line_actual_invalid_line():
    assert (
        prediction_outcomes_module._line_actual(
            "total_games", "not a number", "over", SimpleNamespace(), "p1"
        )
        is None
    )


def test_line_actual_non_finite_line():
    assert (
        prediction_outcomes_module._line_actual(
            "total_games", float("inf"), "over", SimpleNamespace(), "p1"
        )
        is None
    )


class _Row:
    def __init__(self, **kwargs):
        self._data = kwargs

    def __getitem__(self, key):
        return self._data[key]


def test_line_actual_unreliable_score():
    row = _Row(comment="RET", score="6-4 3-2 RET")
    assert prediction_outcomes_module._line_actual("total_games", 20.5, "over", row, "p1") is None


def test_line_failure_reason_invalid_line():
    assert (
        prediction_outcomes_module._line_failure_reason(
            "total_games", "not a number", "over", SimpleNamespace(), "p1"
        )
        == "invalid_line"
    )


def test_line_failure_reason_non_finite():
    assert (
        prediction_outcomes_module._line_failure_reason(
            "total_games", float("inf"), "over", SimpleNamespace(), "p1"
        )
        == "invalid_line"
    )


def test_line_failure_reason_unreliable_score():
    row = _Row(comment="RET", score="6-4 3-2 RET")
    assert (
        prediction_outcomes_module._line_failure_reason("total_games", 20.5, "over", row, "p1")
        == "unreliable_score"
    )


def test_unknown_winner_reason(tmp_path):
    repo = _seed(tmp_path / "unknown-winner.db", score="unparseable")
    report = backfill_prediction_outcomes(repo)
    assert report["skipped_by_reason"] == {"unknown_winner": 1}


def test_pair_mismatch_line_market(tmp_path):
    repo = _seed_line(
        tmp_path / "pair-mismatch-line.db",
        market="total_games",
        outcome="over",
        line=20.5,
        score="6-4 6-4",
        result_a="Someone Else",
        result_b="Another Player",
    )
    report = backfill_prediction_outcomes(repo)
    assert report["skipped_by_reason"] == {"pair_mismatch": 1}


def test_pair_mismatch_line_market_with_resolver(tmp_path, monkeypatch):
    class WrongResolver:
        def resolve(self, key):
            return SimpleNamespace(canonical_name="unrelated")

    monkeypatch.setattr(prediction_outcomes_module, "_resolver_for", lambda _repo: WrongResolver())
    repo = _seed_line(
        tmp_path / "pair-mismatch-resolver.db",
        market="total_games",
        outcome="over",
        line=20.5,
        score="6-4 6-4",
        result_a="Someone Else",
        result_b="Another Player",
    )
    report = backfill_prediction_outcomes(repo)
    assert report["skipped_by_reason"] == {"pair_mismatch": 1}


def test_invalid_probability_reason(tmp_path):
    repo = _seed(tmp_path / "invalid-prob.db", model_prob="invalid")
    report = backfill_prediction_outcomes(repo)
    assert report["skipped_by_reason"] == {"invalid_probability": 1}


def test_line_actual_unreliable_score_forced(monkeypatch):
    monkeypatch.setattr(
        prediction_outcomes_module, "parse_tennis_score", lambda *args, **kwargs: None
    )
    row = _Row(comment="", score="anything")
    assert prediction_outcomes_module._line_actual("total_games", 20.5, "over", row, "p1") is None


def test_line_failure_reason_unreliable_score_forced(monkeypatch):
    monkeypatch.setattr(
        prediction_outcomes_module, "parse_tennis_score", lambda *args, **kwargs: None
    )
    row = _Row(comment="", score="anything")
    assert (
        prediction_outcomes_module._line_failure_reason("total_games", 20.5, "over", row, "p1")
        == "unreliable_score"
    )


class _RowNoComment:
    def __getitem__(self, key):
        if key == "comment":
            raise KeyError("comment")
        return ""


def test_line_actual_comment_key_error(monkeypatch):
    monkeypatch.setattr(
        prediction_outcomes_module, "parse_tennis_score", lambda *args, **kwargs: None
    )
    row = _RowNoComment()
    assert prediction_outcomes_module._line_actual("total_games", 20.5, "over", row, "p1") is None


def test_line_failure_reason_comment_key_error(monkeypatch):
    monkeypatch.setattr(
        prediction_outcomes_module, "parse_tennis_score", lambda *args, **kwargs: None
    )
    row = _RowNoComment()
    assert (
        prediction_outcomes_module._line_failure_reason("total_games", 20.5, "over", row, "p1")
        == "unreliable_score"
    )
