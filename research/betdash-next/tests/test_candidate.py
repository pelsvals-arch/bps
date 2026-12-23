from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from betdash_next.evaluation import evaluate
from betdash_next.ratings import PrequentialElo, build_features
from betdash_next.types import DataContractError, Match, load_csv
from betdash_next.walkforward import Prediction, walk_forward


def make_match(
    match_id: str,
    day: int,
    player_a: str,
    player_b: str,
    winner: str,
    surface: str = "hard",
) -> Match:
    start = datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=day)
    return Match(match_id, start, "ATP", surface, 3, player_a, player_b, winner)


def test_same_day_results_do_not_leak_into_same_day_features() -> None:
    original = [
        make_match("a", 0, "p1", "p2", "p1"),
        make_match("b", 0, "p1", "p3", "p1"),
        make_match("c", 1, "p1", "p4", "p1"),
    ]
    changed = [
        make_match("a", 0, "p1", "p2", "p2"),
        make_match("b", 0, "p1", "p3", "p3"),
        make_match("c", 1, "p1", "p4", "p1"),
    ]
    first_features = build_features(original)
    changed_features = build_features(changed)
    assert first_features[0].x == changed_features[0].x
    assert first_features[1].x == changed_features[1].x
    assert first_features[2].x != changed_features[2].x


def test_multiple_same_day_matches_apply_full_elo_updates() -> None:
    model = PrequentialElo(k=24.0)
    model.transform(
        [
            make_match("a", 0, "p1", "p2", "p1"),
            make_match("b", 0, "p1", "p3", "p1"),
        ]
    )
    assert model.players["p1"].elo == pytest.approx(1524.0)
    assert model.players["p2"].elo == pytest.approx(1488.0)
    assert model.players["p3"].elo == pytest.approx(1488.0)
    assert model.players["p1"].surface_elo["hard"] == pytest.approx(1524.0)


def test_reversed_player_order_reverses_rating_differences() -> None:
    matches = [
        make_match("a", 0, "a", "b", "a"),
        make_match("b", 1, "a", "c", "a"),
    ]
    base = build_features(matches)[1].x
    reversed_match = Match("b2", matches[1].start, "ATP", "hard", 3, "c", "a", "a")
    reversed_features = build_features([matches[0], reversed_match])[1].x
    assert base["elo_diff"] == -reversed_features["elo_diff"]
    assert base["surface_elo_diff"] == -reversed_features["surface_elo_diff"]


def test_csv_rejects_timezone_naive_match_start(tmp_path) -> None:
    path = tmp_path / "bad.csv"
    path.write_text(
        "match_id,match_start_at,tour,surface,best_of,player_1_id,player_2_id,winner_id\n"
        "m1,2024-01-01T12:00:00,ATP,hard,3,a,b,a\n",
        encoding="utf-8",
    )
    with pytest.raises(DataContractError, match="UTC offset"):
        load_csv(path)


def test_market_requires_both_odds_and_pre_match_timestamp() -> None:
    from betdash_next.types import validate

    match = Match(
        "x",
        datetime(2024, 1, 1, tzinfo=UTC),
        "ATP",
        "hard",
        3,
        "a",
        "b",
        "a",
        odds_p1=1.8,
        odds_p2=2.0,
    )
    with pytest.raises(DataContractError, match="timestamp"):
        validate([match])


def test_walk_forward_keeps_oof_and_final_holdout_separate() -> None:
    start = datetime(2020, 1, 1, tzinfo=UTC)
    matches = []
    for index in range(400):
        player_a = f"p{index % 11}"
        player_b = f"q{index % 13}"
        winner = player_a if index % 3 else player_b
        matches.append(
            Match(
                str(index),
                start + timedelta(days=index),
                "WTA" if index % 2 else "ATP",
                "clay" if index % 3 else "hard",
                3,
                player_a,
                player_b,
                winner,
            )
        )
    oof, holdout, folds, info = walk_forward(
        build_features(matches),
        min_train=30,
        test_days=30,
        holdout_days=60,
        embargo_days=1,
    )
    assert oof and holdout and folds
    assert all(row.split == "oof" for row in oof)
    assert all(row.split == "final_holdout" for row in holdout)
    assert max(row.match_date for row in oof) < min(row.match_date for row in holdout)
    assert all(fold.train_end < fold.test_start for fold in folds)
    assert info["holdout"]["status"] == "predicted"
    assert any(row.calibration_method == "platt_time_tail" for row in holdout)


def test_evaluation_reports_metrics_and_matched_market_sample() -> None:
    start = datetime(2024, 1, 1).date()
    rows = [
        Prediction(
            str(index),
            (start + timedelta(days=index // 2)).isoformat(),
            "ATP",
            "hard",
            index % 2,
            0.5,
            0.52,
            0.55,
            0.54 if index < 10 else None,
            1,
            "oof",
        )
        for index in range(30)
    ]
    result = evaluate(rows, bootstrap_samples=30)
    assert result["n"] == 30
    assert result["market_matched_n"] == 10
    assert result["logistic_minus_elo"]["ci95"] is not None
    assert result["p_logistic"]["calibration"]["slope"] is not None


def test_date_precision_is_explicit_and_cannot_use_market_odds(tmp_path) -> None:
    path = tmp_path / "date-only.csv"
    path.write_text(
        "match_id,match_start_at,time_precision,tour,surface,best_of,player_1_id,player_2_id,winner_id\n"
        "m1,2024-01-02,date,ATP,unknown,3,a,b,a\n",
        encoding="utf-8",
    )
    rows = load_csv(path)
    assert rows[0].time_precision == "date"
    assert rows[0].day.isoformat() == "2024-01-02"

    invalid = tmp_path / "date-with-odds.csv"
    invalid.write_text(
        "match_id,match_start_at,time_precision,tour,surface,best_of,player_1_id,player_2_id,winner_id,"
        "odds_p1,odds_p2,odds_observed_at\n"
        "m2,2024-01-02,date,ATP,unknown,3,a,b,a,1.8,2.1,2024-01-01T10:00:00Z\n",
        encoding="utf-8",
    )
    with pytest.raises(DataContractError, match="date-only"):
        load_csv(invalid)


def test_incremental_transform_rejects_split_same_day_batches() -> None:
    model = PrequentialElo()
    first = make_match("first", 0, "a", "b", "a")
    second = make_match("second", 0, "a", "c", "a")
    model.transform([first])
    elo_after_first = model.players["a"].elo

    with pytest.raises(ValueError, match="same-day batches"):
        model.transform([second])

    assert model.players["a"].elo == elo_after_first
    assert model.players["c"].total_n == 0


def test_incremental_transform_rejects_out_of_order_days() -> None:
    model = PrequentialElo()
    model.transform([make_match("later", 3, "a", "b", "a")])

    with pytest.raises(ValueError, match="advance by UTC day"):
        model.transform([make_match("earlier", 2, "a", "c", "a")])

    assert model.players["c"].total_n == 0


@pytest.mark.parametrize("invalid_c", [float("nan"), float("inf"), float("-inf"), 0.0, -0.1])
def test_walk_forward_rejects_non_positive_or_non_finite_regularization(invalid_c) -> None:
    with pytest.raises(ValueError, match="invalid walk-forward settings"):
        walk_forward([], c=invalid_c)


@pytest.mark.parametrize(
    ("match_id", "player_a", "player_b"),
    [(" ", "a", "b"), ("m", " ", "b"), ("m", "a ", "b")],
)
def test_validate_rejects_blank_or_padded_canonical_ids(match_id, player_a, player_b) -> None:
    from betdash_next.types import validate

    match = Match(
        match_id,
        datetime(2024, 1, 1, tzinfo=UTC),
        "ATP",
        "hard",
        3,
        player_a,
        player_b,
        player_a,
    )
    with pytest.raises(DataContractError, match="invalid match or participant IDs"):
        validate([match])


def test_walk_forward_reports_when_final_holdout_covers_entire_dataset() -> None:
    start = datetime(2020, 1, 1, tzinfo=UTC)
    matches = [
        Match(
            str(index),
            start + timedelta(days=index),
            "OTHER",
            "unknown",
            3,
            f"a{index}",
            f"b{index}",
            f"a{index}" if index % 2 else f"b{index}",
        )
        for index in range(12)
    ]
    oof, holdout, folds, info = walk_forward(
        build_features(matches),
        min_train=2,
        test_days=5,
        holdout_days=30,
    )

    assert oof == []
    assert holdout == []
    assert folds == []
    assert info["status"] == "insufficient_dataset_span"
    assert info["dataset"] == {
        "start": "2020-01-01",
        "end": "2020-01-12",
        "unique_dates": 12,
    }
    assert info["requested"]["holdout_days"] == 30
    assert info["holdout"]["status"] == "holdout_window_covers_entire_dataset"


def test_time_tail_platt_calibration_uses_regularized_logistic(monkeypatch) -> None:
    from betdash_next import walkforward

    observed_c: list[float | None] = []
    original = walkforward.LogisticRegression

    def recording_logistic(*args, **kwargs):
        observed_c.append(kwargs.get("C"))
        return original(*args, **kwargs)

    monkeypatch.setattr(walkforward, "LogisticRegression", recording_logistic)

    matches = []
    for day in range(40):
        for index in range(10):
            player_a = f"player-a-{index}"
            player_b = f"player-b-{index}"
            winner = player_a if (day + index) % 2 == 0 else player_b
            matches.append(
                make_match(
                    f"calibration-{day}-{index}",
                    day,
                    player_a,
                    player_b,
                    winner,
                )
            )

    features = build_features(matches)
    predictions = walkforward._predict(
        features[:-10],
        features[-10:],
        c=0.1,
        seed=17,
        fold=1,
        split="oof",
    )

    assert predictions
    assert predictions[0].calibration_method == "platt_time_tail"
    assert 0.1 in observed_c
    assert walkforward.PLATT_REGULARIZATION_C in observed_c
    assert 1e6 not in observed_c
    assert all(
        0.0 < prediction.p_logistic < 1.0
        for prediction in predictions
    )

