from __future__ import annotations

import json

import pytest

from betdash.live.paper_trade import (
    FinalMatch,
    PaperSignal,
    append_signals,
    final_match_from_entry,
    load_signals,
    settle_records,
    settle_signal,
    summarize,
)


def _signal(**overrides) -> PaperSignal:
    values = {
        "recorded_at": "2026-12-07T10:00:00+00:00",
        "match_id": "M1",
        "player1": "Alpha",
        "player2": "Bravo",
        "market": "match_winner",
        "line": None,
        "side": "home",
        "odds": 2.0,
        "model_probability": 0.6,
        "market_probability": 0.5,
        "edge": 0.2,
        "kelly_fraction": 0.1,
        "set_index": 0,
        "state": {"games": [3, 2], "points": [1, 0]},
    }
    values.update(overrides)
    return PaperSignal(**values)


def _final(
    sets_p1: int = 2,
    sets_p2: int = 0,
    set_scores: tuple[tuple[int, int], ...] = ((6, 4), (7, 5)),
) -> FinalMatch:
    return FinalMatch(sets_p1, sets_p2, set_scores)


def _entry(status: str = "finished", **overrides) -> dict:
    values = {
        "status": status,
        "home_score": 2,
        "away_score": 1,
        "periods": [
            {"name": "Set 1", "home": 6, "away": 4},
            {"name": "Set 2", "home": 3, "away": 6},
            {"name": "Set 3", "home": 7, "away": 5},
        ],
    }
    values.update(overrides)
    return values


def test_final_match_from_entry() -> None:
    final = final_match_from_entry(_entry())
    assert final == FinalMatch(2, 1, ((6, 4), (3, 6), (7, 5)))
    assert final is not None
    assert final.total_games == 31
    assert final.margin == 1
    assert final_match_from_entry(_entry(status="live")) is None
    assert final_match_from_entry({"status": "finished", "periods": []}) is None


def test_settle_match_winner_both_sides() -> None:
    final = _final()
    assert settle_signal(_signal(side="home"), final) == "won"
    assert settle_signal(_signal(side="away"), final) == "lost"
    assert settle_signal(_signal(), _final(1, 1)) is None


def test_settle_set_winner_uses_set_index() -> None:
    final = _final(set_scores=((6, 4), (3, 6), (7, 5)))
    assert settle_signal(_signal(market="set_winner", set_index=1, side="home"), final) == "lost"
    assert settle_signal(_signal(market="set_winner", set_index=1, side="away"), final) == "won"
    assert settle_signal(_signal(market="set_winner", set_index=9), final) == "void"


def test_settle_handicap_sign() -> None:
    final = _final(set_scores=((6, 4), (6, 4)))
    # margin +4: home +1.5 covers, away -1.5 does not
    assert settle_signal(_signal(market="game_handicap", line=1.5, side="home"), final) == "won"
    assert settle_signal(_signal(market="game_handicap", line=1.5, side="away"), final) == "lost"
    # home -3.5 does not cover a 4-game win? margin 4 > 3.5 -> covers
    assert settle_signal(_signal(market="game_handicap", line=-3.5, side="home"), final) == "won"
    assert settle_signal(_signal(market="game_handicap", line=-4.5, side="home"), final) == "lost"


def test_settle_totals() -> None:
    final = _final(set_scores=((6, 4), (7, 5)))
    assert settle_signal(_signal(market="match_total", line=20.5, side="over"), final) == "won"
    assert settle_signal(_signal(market="match_total", line=20.5, side="under"), final) == "lost"
    assert settle_signal(_signal(market="set_total", line=10.5, side="under"), final) == "won"
    assert settle_signal(_signal(market="set_total", line=8.5, side="over"), final) == "won"
    assert settle_signal(_signal(market="set_total", line=8.5, set_index=5), final) == "void"


def test_settle_records_updates_only_open() -> None:
    records = [
        _signal(match_id="M1"),
        _signal(match_id="M1", status="won"),
        _signal(match_id="M2"),
    ]
    settled = settle_records(records, {"M1": _final()})
    assert settled[0].status == "won"
    assert settled[0].final_score == "2-0 6-4 7-5"
    assert settled[1].status == "won"
    assert settled[2].status == "open"


def test_append_and_load_roundtrip(tmp_path) -> None:
    path = tmp_path / "signals.jsonl"
    assert load_signals(path) == []
    assert append_signals(path, [_signal(), _signal(side="away")]) == 2
    assert append_signals(path, [_signal(market="set_winner")]) == 1
    loaded = load_signals(path)
    assert [item.side for item in loaded] == ["home", "away", "home"]
    assert loaded[0] == _signal()


def test_load_signals_skips_malformed(tmp_path) -> None:
    path = tmp_path / "signals.jsonl"
    path.write_text(json.dumps(_signal().as_dict()) + "\nnot json\n{}\n", encoding="utf-8")
    assert len(load_signals(path)) == 1


def test_summarize_metrics() -> None:
    records = [
        _signal(status="won", odds=2.0, kelly_fraction=0.1),
        _signal(status="lost", odds=3.0, kelly_fraction=0.05),
        _signal(status="open"),
    ]
    summary = summarize(records, bankroll=1000.0)
    assert summary["signals"] == 3
    assert summary["settled"] == 2
    assert summary["open"] == 1
    assert summary["wins"] == 1
    assert summary["hit_rate"] == pytest.approx(0.5)
    assert summary["staked"] == pytest.approx(150.0)
    assert summary["pnl"] == pytest.approx(50.0)
    assert summary["roi"] == pytest.approx(50.0 / 150.0)
    assert summary["by_market"]["match_winner"]["n"] == 2


def test_summarize_reports_max_drawdown_and_avg_odds() -> None:
    records = [
        _signal(status="won", odds=2.0, kelly_fraction=0.1),
        _signal(status="lost", odds=2.0, kelly_fraction=0.2),
        _signal(status="won", odds=3.0, kelly_fraction=0.1),
    ]
    summary = summarize(records, bankroll=1000.0)
    # sequential P&L: +100, -200, +200 -> peak 100, trough -100
    assert summary["max_drawdown"] == pytest.approx(200.0)
    assert summary["max_drawdown_pct"] == pytest.approx(200.0 / 1100.0)
    assert summary["avg_odds"] == pytest.approx(7.0 / 3.0)


def test_summarize_reports_prior_source_breakdown() -> None:
    records = [
        _signal(status="won", edge=0.4, state={"prior_source": "market"}),
        _signal(status="lost", edge=0.2, state={"prior_source": "market"}),
        _signal(status="won", edge=0.2, state={"prior_source": "manual"}),
        _signal(status="open", edge=0.9, state={"prior_source": "market"}),
    ]
    summary = summarize(records, bankroll=1000.0)
    by_source = summary["by_prior_source"]
    assert set(by_source) == {"market", "manual"}
    market = by_source["market"]
    assert market["n"] == 2
    assert market["wins"] == 1
    assert market["roi"] == pytest.approx(0.0)
    manual = by_source["manual"]
    assert manual["n"] == 1
    assert manual["wins"] == 1
    assert manual["pnl"] == pytest.approx(100.0)


def test_summarize_reports_edge_buckets() -> None:
    records = [
        _signal(
            status="won",
            edge=0.05,
            odds=2.0,
            kelly_fraction=0.1,
            model_probability=0.55,
            market_probability=0.5,
        ),
        _signal(
            status="lost",
            edge=0.2,
            odds=2.0,
            kelly_fraction=0.1,
            model_probability=0.6,
            market_probability=0.5,
        ),
        _signal(
            status="won",
            edge=0.4,
            odds=2.5,
            kelly_fraction=0.1,
            model_probability=0.56,
            market_probability=0.4,
        ),
    ]
    summary = summarize(records, bankroll=1000.0)
    by_edge = summary["by_edge"]
    assert set(by_edge) == {"<0.1", "0.1-0.3", ">=0.3"}
    low = by_edge["<0.1"]
    assert low["n"] == 1
    assert low["wins"] == 1
    assert low["pnl"] == pytest.approx(100.0)
    assert low["roi"] == pytest.approx(1.0)
    assert low["avg_edge"] == pytest.approx(0.05)
    assert low["avg_model_probability"] == pytest.approx(0.55)
    assert low["avg_market_probability"] == pytest.approx(0.5)
    high = by_edge[">=0.3"]
    assert high["n"] == 1
    assert high["pnl"] == pytest.approx(150.0)


def test_summarize_reports_bootstrap_confidence_intervals() -> None:
    records = [
        _signal(status="won", odds=2.0, kelly_fraction=0.1),
        _signal(status="lost", odds=2.0, kelly_fraction=0.1),
        _signal(status="won", odds=3.0, kelly_fraction=0.1),
    ]
    summary = summarize(records, bankroll=1000.0)
    roi_ci = summary["roi_ci95"]
    hit_rate_ci = summary["hit_rate_ci95"]
    assert roi_ci is not None
    assert hit_rate_ci is not None
    assert roi_ci[0] <= summary["roi"] <= roi_ci[1]
    assert hit_rate_ci[0] <= summary["hit_rate"] <= hit_rate_ci[1]
    assert summary["roi_ci95"] == summarize(records, bankroll=1000.0)["roi_ci95"]


def test_paper_signal_key_is_stable_and_state_aware() -> None:
    first = _signal()
    same = _signal()
    different = _signal(state={"games": [0, 0]})

    assert first.key == same.key
    assert first.key != different.key
    assert first.key[0] == "M1"


def test_load_signals_skips_blank_lines(tmp_path) -> None:
    path = tmp_path / "signals.jsonl"
    path.write_text("\n" + json.dumps(_signal().as_dict()) + "\n\n", encoding="utf-8")

    assert len(load_signals(path)) == 1


def test_final_match_from_entry_skips_bad_periods_and_derives_sets() -> None:
    entry = _entry(
        periods=[
            "not a mapping",
            {"home": "six", "away": 4},
            {"home": 6, "away": 4},
            {"home": 7, "away": 5},
        ],
        home_score="bad",
        away_score=None,
    )

    final = final_match_from_entry(entry)

    assert final == FinalMatch(2, 0, ((6, 4), (7, 5)))


def test_settle_signal_returns_none_for_tied_set_and_void_for_unknown_market() -> None:
    final = _final(set_scores=((6, 6),))

    assert settle_signal(_signal(market="set_winner", set_index=0), final) is None
    assert settle_signal(_signal(market="odd_market"), final) == "void"


def test_settle_records_keeps_undecidable_signals_open() -> None:
    record = _signal(match_id="M1", market="set_winner", set_index=0)

    settled = settle_records([record], {"M1": _final(set_scores=((6, 6),))})

    assert settled[0].status == "open"


def test_bootstrap_intervals_are_none_without_settled_signals() -> None:
    from betdash.live.paper_trade import _bootstrap_hit_rate_ci, _bootstrap_roi_ci

    assert _bootstrap_roi_ci([], 1000.0) is None
    assert _bootstrap_hit_rate_ci([]) is None


def test_bootstrap_resamples_whole_matches_for_correlated_signals() -> None:
    from betdash.live.paper_trade import _bootstrap_hit_rate_ci, _bootstrap_roi_ci

    # Nine winning signals from one match plus one loss from another: signals
    # within a match are correlated, so the interval must allow "match B only".
    records = [
        _signal(match_id="A", status="won", odds=2.0, kelly_fraction=0.1) for _ in range(9)
    ] + [_signal(match_id="B", status="lost", odds=2.0, kelly_fraction=0.1)]

    roi_ci = _bootstrap_roi_ci(records, 1000.0)
    hit_ci = _bootstrap_hit_rate_ci(records)
    summary = summarize(records, bankroll=1000.0)

    assert roi_ci is not None and hit_ci is not None
    assert summary["bootstrap_unit"] == "match"
    assert roi_ci[0] == pytest.approx(-1.0)
    assert hit_ci[0] == pytest.approx(0.0)


def test_summarize_falls_back_to_signal_bootstrap_for_one_match() -> None:
    records = [_signal(match_id="A", status="won"), _signal(match_id="A", status="lost")]
    assert summarize(records, bankroll=1000.0)["bootstrap_unit"] == "signal"


def test_summarize_uses_signal_bootstrap_when_matches_are_singletons() -> None:
    records = [
        _signal(match_id="A", status="won"),
        _signal(match_id="B", status="lost"),
    ]
    assert summarize(records, bankroll=1000.0)["bootstrap_unit"] == "signal"


def test_summarize_reports_compounded_kelly_curve() -> None:
    records = [
        _signal(match_id="A", status="won", odds=2.0, kelly_fraction=0.1),
        _signal(match_id="A", status="lost", odds=2.0, kelly_fraction=0.2),
        _signal(match_id="A", status="won", odds=3.0, kelly_fraction=0.1),
    ]
    curve = summarize(records, bankroll=1000.0)["kelly_compounded"]
    # 1000 -> win 10% at 2.0 (+100) -> 1100
    # 1100 -> lose 20% (-220) -> 880
    # 880 -> win 10% at 3.0 (+176) -> 1056
    assert curve["bets"] == 3
    assert curve["bankroll_start"] == pytest.approx(1000.0)
    assert curve["final_bankroll"] == pytest.approx(1056.0)
    assert curve["growth_x"] == pytest.approx(1.056)
    assert curve["max_drawdown_pct"] == pytest.approx(220.0 / 1100.0)
    assert curve["busted"] is False


def test_summarize_kelly_curve_marks_busted_bankroll() -> None:
    records = [
        _signal(match_id="A", status="lost", kelly_fraction=1.0),
        _signal(match_id="A", status="won", odds=2.0, kelly_fraction=1.0),
    ]
    curve = summarize(records, bankroll=1000.0)["kelly_compounded"]
    assert curve["bets"] == 1
    assert curve["final_bankroll"] == pytest.approx(0.0)
    assert curve["busted"] is True
