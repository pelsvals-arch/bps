"""Edge-case coverage for feature extraction: bad inputs, history quirks, caches."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from betdash.data.sackmann import ensure_sackmann_tables
from betdash.db.repository import Repository, Snapshot
from betdash.models import features as features_module
from betdash.normalize.models import CanonicalEvent
from betdash.results.ingest import ResultRow

START = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def _event(
    uid: str = "e-features",
    p1: str = "name:Alice Smith",
    p2: str = "name:Bob Jones",
    start_at: Any = START,
) -> CanonicalEvent:
    return CanonicalEvent(
        event_uid=uid,
        sport="tennis",
        league="ATP",
        participant_ids=(p1, p2),
        start_at=start_at,
        mapping_confidence=0.99,
    )


def _insert_sackmann(repo: Repository, matches: list[dict[str, Any]]) -> None:
    defaults: dict[str, Any] = {
        "tourney_date": "20250601",
        "surface": "Hard",
        "best_of": 3,
        "winner_name": "Alice Smith",
        "loser_name": "Bob Jones",
        "w_svpt": 60,
        "w_1stWon": 30,
        "w_2ndWon": 10,
        "l_svpt": 55,
        "l_1stWon": 20,
        "l_2ndWon": 8,
        "is_retirement": 0,
        "winner_rank": 10,
        "loser_rank": 20,
    }
    conn = sqlite3.connect(repo.path)
    try:
        ensure_sackmann_tables(conn)
        for index, overrides in enumerate(matches, start=1):
            row = dict(defaults, **overrides)
            conn.execute(
                """
                INSERT INTO sackmann_matches(
                    tour, tourney_id, tourney_name, surface, tourney_date, match_num,
                    winner_id, winner_name, loser_id, loser_name, score, best_of,
                    w_svpt, w_1stWon, w_2ndWon, l_svpt, l_1stWon, l_2ndWon,
                    is_retirement, winner_rank, loser_rank
                ) VALUES ('atp', ?, 'Test', ?, ?, ?, ?, ?, ?, ?, '6-4 6-4', ?,
                          ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"t{index}",
                    row["surface"],
                    row["tourney_date"],
                    index,
                    100 + index,
                    row["winner_name"],
                    200 + index,
                    row["loser_name"],
                    row["best_of"],
                    row["w_svpt"],
                    row["w_1stWon"],
                    row["w_2ndWon"],
                    row["l_svpt"],
                    row["l_1stWon"],
                    row["l_2ndWon"],
                    row["is_retirement"],
                    row["winner_rank"],
                    row["loser_rank"],
                ),
            )
        conn.commit()
    finally:
        conn.close()


class _RecordingResolver:
    def __init__(self) -> None:
        self.probes: list[str] = []

    def resolve(self, name: str) -> None:
        self.probes.append(name)
        return None


def test_to_dt_normalizes_naive_datetimes_and_rejects_invalid_values():
    assert features_module._to_dt(None) is None
    assert features_module._to_dt("not-a-date") is None
    assert features_module._to_dt(datetime(2026, 1, 2, 3, 4)) == datetime(
        2026, 1, 2, 3, 4, tzinfo=timezone.utc
    )


def test_build_features_returns_empty_without_usable_start(tmp_path):
    repo = Repository(str(tmp_path / "no_start.db"))

    assert features_module.build_features(_event(start_at=None), repo) == {}
    assert features_module.build_features(_event(start_at="not-a-date"), repo) == {}


def test_parse_result_date_supports_legacy_and_aware_formats():
    assert features_module._parse_result_date("") is None
    assert features_module._parse_result_date("2026-01-02") == datetime(
        2026, 1, 2, tzinfo=timezone.utc
    )
    assert features_module._parse_result_date("2026-01-02T03:04:05+02:00") == datetime(
        2026, 1, 2, 1, 4, 5, tzinfo=timezone.utc
    )
    assert features_module._parse_result_date("02/01/2026") == datetime(
        2026, 1, 2, tzinfo=timezone.utc
    )
    assert features_module._parse_result_date("02.01.2026") == datetime(
        2026, 1, 2, tzinfo=timezone.utc
    )
    assert features_module._parse_result_date("garbage") is None


def test_build_features_ignores_unparseable_snapshot_odds(tmp_path):
    repo = Repository(str(tmp_path / "odds.db"))
    event = _event()
    observed = START - timedelta(days=1)
    repo.save_snapshots(
        [
            Snapshot(event.event_uid, "book", "match_winner", "p1", "oops", observed, "s", "v1"),
            Snapshot(event.event_uid, "book", "match_winner", "p2", 2.0, observed, "s", "v1"),
        ]
    )

    feats = features_module.build_features(event, repo, include_sackmann=False)

    assert feats["market_p1_consensus"] == 0.5
    assert feats["coverage_count"] == 1.0


def test_market_consensus_uses_median_of_per_book_de_vig(tmp_path):
    repo = Repository(str(tmp_path / "consensus.db"))
    event = _event()
    observed = START - timedelta(hours=1)
    repo.save_snapshots(
        [
            Snapshot(event.event_uid, "book-a", "match_winner", "p1", 1.5, observed, "s", "v1"),
            Snapshot(event.event_uid, "book-a", "match_winner", "p2", 3.0, observed, "s", "v1"),
            Snapshot(event.event_uid, "book-b", "match_winner", "p1", 1.5, observed, "s", "v1"),
            Snapshot(event.event_uid, "book-b", "match_winner", "p2", 2.0, observed, "s", "v1"),
        ]
    )

    feats = features_module.build_features(event, repo, include_sackmann=False)

    # Book de-vig p1: 0.667 and 0.571 -> median 0.619. The old best-price
    # estimate used max(1.5) / max(3.0) and returned 0.667.
    assert feats["market_p1_consensus"] == pytest.approx(0.619, abs=0.002)
    assert feats["market_p1_consensus"] < 0.65


def test_result_rows_with_unknown_winner_do_not_pollute_history(tmp_path):
    repo = Repository(str(tmp_path / "scores.db"))
    event = _event()
    repo.save_result(
        "r-bad",
        ResultRow(
            participant_a="Alice Smith",
            participant_b="Bob Jones",
            date="2026-01-05",
            score="",
            league="ATP",
            source="manual",
        ),
    )
    repo.save_result(
        "r-good",
        ResultRow(
            participant_a="Alice Smith",
            participant_b="Bob Jones",
            date="2026-01-06",
            score="2-0",
            league="ATP",
        ),
    )

    feats = features_module.build_features(event, repo, include_sackmann=False)

    assert feats["p1_form"] == 1.0
    assert feats["h2h_p1"] == 1.0


def test_sackmann_history_handles_retirements_missing_names_and_bad_numbers(tmp_path):
    repo = Repository(str(tmp_path / "sack_edges.db"))
    _insert_sackmann(
        repo,
        [
            {"is_retirement": 1},  # Alice beats Bob by retirement
            {"tourney_date": "20250602", "winner_name": "Eve Black", "loser_name": ""},
            {"tourney_date": "2025xx02"},  # unparseable date is skipped
            {"tourney_date": "20250603", "winner_rank": "not-a-rank"},
        ],
    )

    feats = features_module.build_features(_event(), repo)

    assert feats["p1_matches_365"] == 2.0
    assert feats["p2_matches_365"] == 2.0
    assert feats["p2_retire_risk"] > 0.04


def test_sackmann_history_skips_old_and_surface_less_rows(tmp_path):
    repo = Repository(str(tmp_path / "sack_surface.db"))
    _insert_sackmann(
        repo,
        [
            {
                "tourney_date": "20220101",
                "surface": "Clay",
                "winner_name": "Old Winner",
                "loser_name": "Old Loser",
            },
            {"tourney_date": "20250602", "surface": None},
        ],
    )

    feats = features_module.build_features(_event(), repo)

    assert feats["surface_name"] == ""
    assert feats["p1_surface_win_rate"] == 0.5


def test_sackmann_history_normalizes_unusual_best_of(tmp_path):
    repo = Repository(str(tmp_path / "sack_best_of.db"))
    _insert_sackmann(repo, [{"best_of": 7}])

    feats = features_module.build_features(_event(), repo)

    assert feats["best_of"] == 3


def test_sackmann_canonical_name_strips_prefix_before_resolving(monkeypatch):
    resolver = _RecordingResolver()
    monkeypatch.setattr(features_module, "_SACKMANN_RESOLVER", resolver)
    monkeypatch.setattr(features_module, "_SACKMANN_RESOLVER_DB", None)

    result = features_module._sackmann_canonical_name("name:Zzz Unlisted Player", None)

    assert result == "zzz unlisted player"
    assert resolver.probes == ["Zzz Unlisted Player"]


def test_sackmann_canonical_name_of_empty_value_is_empty():
    assert features_module._sackmann_canonical_name("", None) == ""


def test_sackmann_aliases_of_empty_name_is_empty_set():
    assert features_module._sackmann_aliases("") == set()


def test_sackmann_resolver_without_repository_returns_cached_global(monkeypatch):
    monkeypatch.setattr(features_module, "_SACKMANN_RESOLVER", None)
    monkeypatch.setattr(features_module, "_SACKMANN_RESOLVER_DB", None)

    assert features_module._sackmann_resolver() is None


def test_clear_sackmann_alias_cache_resets_cached_state(monkeypatch):
    monkeypatch.setattr(features_module, "_SACKMANN_PLAYER_ALIAS_MAP", {"a": "b"})
    monkeypatch.setattr(features_module, "_SACKMANN_RESOLVER", object())
    monkeypatch.setattr(features_module, "_SACKMANN_RESOLVER_DB", "db")

    features_module.clear_sackmann_alias_cache()

    assert features_module._SACKMANN_PLAYER_ALIAS_MAP is None
    assert features_module._SACKMANN_RESOLVER is None
    assert features_module._SACKMANN_RESOLVER_DB is None


def test_remember_sackmann_rows_replaces_stale_entry_for_same_cutoff():
    cache = features_module._SACKMANN_ROWS_CACHE
    cache.clear()
    try:
        features_module._remember_sackmann_rows(("db", "20260101", 1), [("old",)])
        features_module._remember_sackmann_rows(("db", "20260101", 2), [("new",)])

        assert ("db", "20260101", 1) not in cache
        assert cache[("db", "20260101", 2)] == [("new",)]
    finally:
        cache.clear()


def test_remember_sackmann_rows_evicts_when_cache_is_full():
    cache = features_module._SACKMANN_ROWS_CACHE
    cache.clear()
    try:
        for index in range(features_module.SACKMANN_CACHE_MAX_ENTRIES):
            cache[("db", f"202601{index:02d}", index)] = []
        features_module._remember_sackmann_rows(("db", "20990101", 0), [("new",)])

        assert len(cache) == features_module.SACKMANN_CACHE_MAX_ENTRIES
        assert cache[("db", "20990101", 0)] == [("new",)]
    finally:
        cache.clear()


def test_build_features_does_not_guess_event_surface_from_last_played(tmp_path):
    """Surface must not be inferred from players' last played surface.

    A wrong inferred surface (e.g. clay for a hard-court event) biases
    surface_elo and leaks into reasons. Without tournament metadata the
    event surface is unknown and surface_elo must stay neutral.
    """
    repo = Repository(str(tmp_path / "features.db"))
    _insert_sackmann(
        repo,
        [
            {
                "tourney_date": "20260201",
                "surface": "Clay",
                "winner_name": "Alice Smith",
                "loser_name": "Bob Jones",
            }
        ],
    )
    feats = features_module.build_features(_event(), repo)
    assert feats["surface_name"] == ""
    assert feats["p1_surface_elo"] == 1500.0
    assert feats["p2_surface_elo"] == 1500.0
    # Per-surface historical Elo is still tracked; only the selected event
    # surface is unknown.
    assert feats["p1_elo_clay"] != 1500.0 or feats["p2_elo_clay"] != 1500.0


def test_build_features_uses_league_surface_hint_when_present(tmp_path):
    repo = Repository(str(tmp_path / "features.db"))
    _insert_sackmann(
        repo,
        [
            {
                "tourney_date": "20260201",
                "surface": "Clay",
                "winner_name": "Alice Smith",
                "loser_name": "Bob Jones",
            }
        ],
    )
    ev = _event()
    ev = CanonicalEvent(
        event_uid=ev.event_uid,
        sport=ev.sport,
        league="ATP Challenger (хард)",
        participant_ids=ev.participant_ids,
        start_at=ev.start_at,
        mapping_confidence=ev.mapping_confidence,
    )
    feats = features_module.build_features(ev, repo)
    assert feats["surface_name"] == "hard"
    # selected surface follows event hint, not player's last played clay
    assert feats["p1_surface_elo"] == feats["p1_elo_hard"]
