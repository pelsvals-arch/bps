from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from betdash.db.repository import Snapshot
from betdash.markets.consensus import best_price, consensus_prob
from betdash.markets.de_vig import implied_probs

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def make_snapshot(
    bookmaker: str,
    outcome: str,
    odds_decimal: float,
    *,
    market: str = "match_winner",
    event_uid: str = "e1",
    line: float | None = None,
    observed_at: datetime | None = None,
) -> Snapshot:
    return Snapshot(
        event_uid=event_uid,
        bookmaker=bookmaker,
        market=market,
        outcome=outcome,
        odds_decimal=odds_decimal,
        observed_at=observed_at or NOW,
        source_event_id=f"{bookmaker}-{outcome}",
        adapter_version="1",
        line=line,
    )


def test_de_vig_removes_margin():
    p = implied_probs([1.90, 2.10])
    assert abs(sum(p) - 1.0) < 1e-9


def test_single_book_consensus_returns_zero_coverage():
    snaps = [make_snapshot("pari", "p1", 2.0)]
    prob, coverage = consensus_prob(snaps, "p1")
    assert coverage == 0 and prob == 0.0


def test_consensus_de_vigs_each_book_then_averages():
    # Book A: 2.0/2.0 -> fair 0.5/0.5. Book B: 1.8/2.2 -> inverses 0.555..,0.4545..
    # normalized p1 = 0.55, p2 = 0.45. Consensus for p1 = (0.5 + 0.55) / 2.
    snaps = [
        make_snapshot("a", "p1", 2.0),
        make_snapshot("a", "p2", 2.0),
        make_snapshot("b", "p1", 1.8),
        make_snapshot("b", "p2", 2.2),
    ]
    prob, coverage = consensus_prob(snaps, "p1")
    assert coverage == 2
    assert abs(prob - 0.525) < 1e-9


def test_consensus_ignores_books_with_fewer_than_two_outcomes():
    snaps = [
        make_snapshot("a", "p1", 2.0),
        make_snapshot("a", "p2", 2.0),
        make_snapshot("b", "p1", 1.5),  # only one outcome present
        make_snapshot("c", "p1", 1.9),
        make_snapshot("c", "p2", 2.1),
    ]
    prob, coverage = consensus_prob(snaps, "p1")
    assert coverage == 2
    assert 0.0 < prob < 1.0


def test_consensus_accepts_a_single_source_but_reports_coverage_one():
    snaps = [
        make_snapshot("a", "p1", 2.0),
        make_snapshot("a", "p2", 2.0),
        make_snapshot("b", "p1", 1.8),  # missing p2
    ]
    prob, coverage = consensus_prob(snaps, "p1")
    assert prob == 0.5
    assert coverage == 1


def test_json_family_books_count_as_one_source():
    snaps = [
        make_snapshot("pari", "p1", 2.0),
        make_snapshot("pari", "p2", 2.0),
        make_snapshot("fonbet", "p1", 2.0),
        make_snapshot("fonbet", "p2", 2.0),
        make_snapshot("bettery", "p1", 2.0),
        make_snapshot("bettery", "p2", 2.0),
    ]
    prob, coverage = consensus_prob(snaps, "p1")
    assert coverage == 1
    assert abs(prob - 0.5) < 1e-9


def test_json_family_group_uses_the_latest_snapshot_per_outcome():
    early = datetime(2026, 3, 1, 11, 0, tzinfo=timezone.utc)
    snaps = [
        make_snapshot("pari", "p1", 2.0, observed_at=early),
        make_snapshot("pari", "p2", 2.0, observed_at=early),
        make_snapshot("fonbet", "p1", 1.8),
        make_snapshot("fonbet", "p2", 2.2),
    ]
    prob, coverage = consensus_prob(snaps, "p1")
    assert coverage == 1
    assert abs(prob - 0.55) < 1e-9


def test_consensus_excludes_book_missing_target_outcome():
    snaps = [
        make_snapshot("a", "p1", 2.0),
        make_snapshot("a", "p2", 2.0),
        make_snapshot("b", "p2", 1.8),
        make_snapshot("b", "p3", 2.1),  # has two outcomes, but no p1
        make_snapshot("c", "p1", 1.9),
        make_snapshot("c", "p2", 2.1),
    ]
    prob, coverage = consensus_prob(snaps, "p1")
    assert coverage == 2
    assert 0.0 < prob < 1.0


def test_consensus_isolates_markets_and_lines():
    snaps = [
        make_snapshot("a", "p1", 2.0),
        make_snapshot("a", "p2", 2.0),
        make_snapshot("b", "p1", 1.8),
        make_snapshot("b", "p2", 2.2),
        make_snapshot("a", "over", 1.9, market="total_games", line=2.5),
        make_snapshot("a", "under", 1.9, market="total_games", line=2.5),
        make_snapshot("b", "over", 1.9, market="total_games", line=3.5),
        make_snapshot("b", "under", 1.9, market="total_games", line=3.5),
    ]

    prob, coverage = consensus_prob(snaps, "p1")

    assert coverage == 2
    assert abs(prob - 0.525) < 1e-9


def test_consensus_ignores_shared_outcome_labels_in_other_markets():
    snaps = [
        make_snapshot("a", "p1", 2.0),
        make_snapshot("a", "p2", 2.0),
        make_snapshot("b", "p1", 1.8),
        make_snapshot("b", "p2", 2.2),
        make_snapshot("a", "p1", 1.5, market="game_handicap", line=-1.5),
        make_snapshot("a", "p2", 2.5, market="game_handicap", line=-1.5),
        make_snapshot("b", "p1", 1.5, market="game_handicap", line=-1.5),
        make_snapshot("b", "p2", 2.5, market="game_handicap", line=-1.5),
    ]
    prob, coverage = consensus_prob(snaps, "p1")
    assert coverage == 2
    assert abs(prob - 0.525) < 1e-9


def test_consensus_skips_books_with_implausible_overround():
    snaps = [
        make_snapshot("a", "p1", 2.0),
        make_snapshot("a", "p2", 2.0),  # fair p1 = 0.5
        make_snapshot("stale", "p1", 2.5),
        make_snapshot("stale", "p2", 2.5),  # implied sum 0.8: mismatched sides
        make_snapshot("corrupt", "p1", 1.01),
        make_snapshot("corrupt", "p2", 1.01),  # implied sum ~1.98: absurd margin
        make_snapshot("b", "p1", 1.8),
        make_snapshot("b", "p2", 2.2),  # fair p1 = 0.55
    ]
    prob, coverage = consensus_prob(snaps, "p1")
    assert coverage == 2
    assert abs(prob - 0.525) < 1e-9


def test_consensus_uses_median_when_one_book_is_outlier():
    snaps = [
        make_snapshot("a", "p1", 2.0),
        make_snapshot("a", "p2", 2.0),  # fair p1 = 0.5
        make_snapshot("b", "p1", 1.8),
        make_snapshot("b", "p2", 2.2),  # fair p1 = 0.55
        make_snapshot("c", "p1", 1.11111),  # outlier: fair p1 ~= 0.9
        make_snapshot("c", "p2", 10.0),
    ]
    prob, coverage = consensus_prob(snaps, "p1")
    assert coverage == 3
    assert abs(prob - 0.55) < 1e-9


def test_consensus_median_even_book_tie_break():
    def _fair(bookmaker: str, p1: float) -> list[Snapshot]:
        return [
            make_snapshot(bookmaker, "p1", 1 / p1),
            make_snapshot(bookmaker, "p2", 1 / (1 - p1)),
        ]

    snaps = _fair("a", 0.50) + _fair("b", 0.52) + _fair("c", 0.58) + _fair("d", 0.90)
    prob, coverage = consensus_prob(snaps, "p1")
    assert coverage == 4
    assert abs(prob - 0.55) < 1e-9


def test_best_price_returns_maximum_or_none():
    snaps = [
        make_snapshot("a", "p1", 2.0),
        make_snapshot("b", "p1", 2.2),
        make_snapshot("c", "p2", 3.0),
    ]
    assert best_price(snaps, "p1") == 2.2
    assert best_price(snaps, "p2") == 3.0
    assert best_price(snaps, "missing") is None


def test_clv_excluded_without_closing_snapshot():
    from betdash.markets.consensus import clv_included

    assert clv_included(True) is True
    assert clv_included(False) is False


def test_consensus_prob_supports_power_devig_method():
    # For a fair 2-way market, all methods should agree.
    snaps = [
        make_snapshot("a", "p1", 2.0),
        make_snapshot("a", "p2", 2.0),
        make_snapshot("b", "p1", 2.0),
        make_snapshot("b", "p2", 2.0),
    ]
    p_prop, c1 = consensus_prob(snaps, "p1", method="proportional")
    p_power, c2 = consensus_prob(snaps, "p1", method="power")
    p_shin, c3 = consensus_prob(snaps, "p1", method="shin")
    assert c1 == c2 == c3 == 2
    assert p_prop == pytest.approx(0.5)
    assert p_power == pytest.approx(0.5)
    assert p_shin == pytest.approx(0.5)


def test_consensus_prob_shin_differs_on_skewed_margin():
    # Skewed 3-way market; shin should differ slightly from proportional.
    snaps = [
        make_snapshot("a", "p1", 1.5),
        make_snapshot("a", "p2", 3.5),
        make_snapshot("a", "p3", 6.0),
        make_snapshot("b", "p1", 1.5),
        make_snapshot("b", "p2", 3.5),
        make_snapshot("b", "p3", 6.0),
    ]
    p_prop, _ = consensus_prob(snaps, "p1", method="proportional")
    p_shin, _ = consensus_prob(snaps, "p1", method="shin")
    assert p_shin != p_prop
    assert p_shin > p_prop  # favorite gets more under Shin


def test_consensus_skips_books_whose_de_vig_fails(monkeypatch):
    from betdash.markets import consensus as consensus_module

    def boom(odds, method="proportional"):
        raise ValueError("invalid odds total")

    monkeypatch.setattr(consensus_module, "devig_probs", boom)
    snaps = [make_snapshot("a", "p1", 2.0), make_snapshot("a", "p2", 2.0)]

    prob, coverage = consensus_prob(snaps, "p1")

    assert prob == 0.0
    assert coverage == 0


def test_consensus_drops_stale_sources_when_max_age_set():
    old = NOW - timedelta(hours=30)
    snaps = [
        make_snapshot("a", "p1", 2.0, observed_at=NOW),
        make_snapshot("a", "p2", 2.0, observed_at=NOW),
        make_snapshot("b", "p1", 1.8, observed_at=old),
        make_snapshot("b", "p2", 2.2, observed_at=old),
    ]
    prob, coverage = consensus_prob(snaps, "p1", max_age_hours=24.0)
    assert coverage == 1
    assert abs(prob - 0.5) < 1e-9


def test_consensus_max_age_uses_reference_time():
    old = NOW - timedelta(hours=48)
    snaps = [
        make_snapshot("a", "p1", 2.0, observed_at=old),
        make_snapshot("a", "p2", 2.0, observed_at=old),
    ]
    prob, coverage = consensus_prob(snaps, "p1", max_age_hours=24.0, reference_time=NOW)
    assert coverage == 0
    assert prob == 0.0


def test_consensus_without_max_age_keeps_old_snapshots():
    old = NOW - timedelta(days=7)
    snaps = [
        make_snapshot("a", "p1", 2.0, observed_at=old),
        make_snapshot("a", "p2", 2.0, observed_at=old),
    ]
    prob, coverage = consensus_prob(snaps, "p1")
    assert coverage == 1
    assert abs(prob - 0.5) < 1e-9


def test_consensus_skips_out_of_range_outcome_probability(monkeypatch):
    from betdash.markets import consensus as consensus_module

    monkeypatch.setattr(
        consensus_module, "devig_probs", lambda odds, method="proportional": [-0.1, 1.1]
    )
    snaps = [make_snapshot("a", "p1", 2.0), make_snapshot("a", "p2", 2.0)]

    prob, coverage = consensus_prob(snaps, "p1")

    assert prob == 0.0
    assert coverage == 0


def test_consensus_detail_counts_books_and_sources_separately():
    from betdash.markets.consensus import consensus_detail

    snaps = [
        make_snapshot("pari", "p1", 2.0),
        make_snapshot("pari", "p2", 2.0),
        make_snapshot("fonbet", "p1", 2.0),
        make_snapshot("fonbet", "p2", 2.0),
        make_snapshot("other", "p1", 1.8),
        make_snapshot("other", "p2", 2.2),
    ]
    detail = consensus_detail(snaps, "p1")
    assert detail["sources"] == 2
    assert detail["books"] == 3
    assert 0.0 < float(detail["prob"]) < 1.0


def test_consensus_detail_drops_stale_books_from_book_count():
    from betdash.markets.consensus import consensus_detail

    stale = NOW - timedelta(hours=30)
    snaps = [
        make_snapshot("a", "p1", 2.0, observed_at=stale),
        make_snapshot("a", "p2", 2.0, observed_at=stale),
        make_snapshot("b", "p1", 1.9),
        make_snapshot("b", "p2", 2.1),
    ]
    detail = consensus_detail(snaps, "p1", max_age_hours=24.0, reference_time=NOW)
    assert detail["sources"] == 1
    assert detail["books"] == 1
