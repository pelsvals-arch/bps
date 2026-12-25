from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from betdash.normalize.name_resolver import (
    SackmannNameResolver,
    _clean_name,
    _initial_compatible,
    _norm_forms,
    _surname_initial,
    resolve_event_ids,
)


def _canonical_db(tmp_path: Path) -> Path:
    path = tmp_path / "events.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE canonical_events (event_uid TEXT, sport TEXT, participant_ids TEXT)")
    conn.executemany(
        "INSERT INTO canonical_events VALUES (?, ?, ?)",
        [
            ("espn:1", "tennis", '["name:Novak Djokovic"]'),
            ("te:1", "tennis", '["name:Rafael Nadal"]'),
            ("espn:2", "football", '["name:Someone Else"]'),
            ("espn:3", "tennis", '[""]'),
        ],
    )
    conn.commit()
    conn.close()
    return path


def test_clean_name_strips_known_prefixes() -> None:
    assert _clean_name("name: A B") == "A B"
    assert _clean_name("unresolved: C") == "C"
    assert _clean_name("  plain  ") == "plain"


def test_initial_compatibility_requires_both_tokens() -> None:
    assert _initial_compatible("", "a") is False
    assert _initial_compatible("k", "c") is True
    assert _initial_compatible("k", "x") is False


def test_surname_initial_returns_surname_and_initial_pair() -> None:
    assert _surname_initial(["ivanov", "i"]) == ("ivanov", "i")
    assert _surname_initial(["i", "ivanov"]) == ("ivanov", "i")
    assert _surname_initial(["ivanov", "petrov"]) is None
    assert _surname_initial(["ivanov"]) is None


def test_from_canonical_events_keeps_tennis_names(tmp_path: Path) -> None:
    resolver = SackmannNameResolver.from_canonical_events(_canonical_db(tmp_path))
    assert resolver.names == ["Novak Djokovic", "Rafael Nadal"]
    assert resolver.resolve("Novak Djokovic") is not None


def test_from_espn_events_uses_only_espn_prefix(tmp_path: Path) -> None:
    resolver = SackmannNameResolver.from_espn_events(_canonical_db(tmp_path))
    assert resolver.names == ["Novak Djokovic"]


def test_from_recent_events_without_prefixes_is_empty(tmp_path: Path) -> None:
    resolver = SackmannNameResolver.from_recent_events(_canonical_db(tmp_path), prefixes=())
    assert resolver.names == []


def test_from_recent_events_matches_each_prefix(tmp_path: Path) -> None:
    resolver = SackmannNameResolver.from_recent_events(_canonical_db(tmp_path))
    assert resolver.names == ["Novak Djokovic", "Rafael Nadal"]


def test_resolve_handles_prefixes_empty_names_and_low_thresholds() -> None:
    resolver = SackmannNameResolver(["Ivanov Ivan"])
    assert resolver.resolve("unresolved: Ivanov Ivan") is not None
    assert resolver.resolve("") is None
    # The surname/initial heuristic scores 0.95, below an impossible 0.99 bar.
    assert resolver.resolve("Ivanov Z", min_score=0.99) is None


def test_resolve_skips_candidates_without_multi_token_overlap() -> None:
    resolver = SackmannNameResolver(["Ivanov Y"])
    assert resolver.resolve("Ivan X") is None


def test_resolve_rejects_two_multi_tokens_with_one_match() -> None:
    resolver = SackmannNameResolver(["Ivanov Sidorov"])
    assert resolver.resolve("Ivanov Petrov") is None


def test_resolve_rejects_two_single_tokens_without_a_match() -> None:
    resolver = SackmannNameResolver(["Zed Qu"])
    assert resolver.resolve("Z Q") is None


def test_resolve_surname_with_incompatible_initial_is_not_boosted() -> None:
    resolver = SackmannNameResolver(["Ivanov X"])
    # The surname matches, but the initial is incompatible, so the 0.95 boost
    # is skipped and the transliteration variants keep the score under 0.72.
    assert resolver.resolve("Ivanov Z") is None


def test_resolve_single_surname_and_three_tokens() -> None:
    assert SackmannNameResolver(["Ivanov Y"]).resolve("Ivanov") is not None
    three = SackmannNameResolver(["Ivanov Ivan Y"])
    resolved = three.resolve("Ivanov Ivan Y")
    assert resolved is not None
    assert resolved.score >= 0.9


def test_from_db_reads_sackmann_names(tmp_path: Path) -> None:
    path = tmp_path / "sackmann.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE sackmann_matches (winner_name TEXT, loser_name TEXT)")
    conn.executemany(
        "INSERT INTO sackmann_matches VALUES (?, ?)",
        [("Novak Djokovic", "Rafael Nadal"), ("Novak Djokovic", None), (" ", "X Y")],
    )
    conn.commit()
    conn.close()

    resolver = SackmannNameResolver.from_db(path)

    assert set(resolver.names) == {"Novak Djokovic", "X Y", "Rafael Nadal"}
    assert resolver.resolve("Novak Djokovic") is not None


def test_resolve_returns_none_when_name_has_no_usable_tokens() -> None:
    # "ъ" survives normalize_name but transliterates to nothing.
    assert SackmannNameResolver(["Ivanov Ivan"]).resolve("ъ") is None


def test_resolve_scans_key_prefixes_for_small_candidate_sets() -> None:
    # "swer" has no direct key hit, but the prefix scan finds the "swerew"
    # transliteration key of "zverev".
    assert SackmannNameResolver(["Alexander Zverev"]).resolve("Swer") is None


def test_resolve_three_token_query_gets_ninety_percent_floor() -> None:
    resolved = SackmannNameResolver(["Ivanov Ivan Yakovlevich"]).resolve("Ivanov Ivan Yakov")
    assert resolved is not None
    assert resolved.score >= 0.9


def test_resolve_leading_token_equal_to_candidate_last_token_gets_bonus() -> None:
    resolver = SackmannNameResolver(["Xq Bq"])
    resolved = resolver.resolve("Bq Z", min_score=0.5)
    assert resolved is not None
    assert resolved.score == pytest.approx(2 / 3 + 0.04)


def test_resolve_event_ids_returns_none_for_unresolvable_half_mapped_or_undated_events() -> None:
    resolver = SackmannNameResolver(["A B", "C D"])
    good_start = datetime(2026, 1, 1, tzinfo=UTC)

    unresolvable = SimpleNamespace(
        event_uid="E1", participant_ids=("name:A B", "name:Zzz Qqq"), start_at=good_start
    )
    assert resolve_event_ids(unresolvable, resolver) is None

    single = SimpleNamespace(event_uid="E2", participant_ids=("name:A B",), start_at=good_start)
    assert resolve_event_ids(single, resolver) is None

    undated = SimpleNamespace(
        event_uid="E3", participant_ids=("name:A B", "name:C D"), start_at="not-a-date"
    )
    assert resolve_event_ids(undated, resolver) is None

    resolved = resolve_event_ids(
        SimpleNamespace(
            event_uid="E4",
            participant_ids=("name:A B", "unresolved: C D"),
            start_at=good_start,
        ),
        resolver,
    )
    assert resolved is not None
    assert resolved.participant_ids == ("name:A B", "name:C D")


def test_norm_forms_is_cached_for_repeated_input() -> None:
    text = "Ivanov Ivan Ivanovich"
    first = _norm_forms(text)
    second = _norm_forms(text)
    assert first is second
    assert isinstance(first, tuple)


def test_fuzzy_token_equal_matches_sequence_matcher_threshold() -> None:
    from difflib import SequenceMatcher

    from betdash.normalize.name_resolver import _fuzzy_token_equal

    tokens = ("sanchez", "sanches", "s", "a", "martinez", "martines", "djokovic", "dzhokovich")
    for a in tokens:
        for b in tokens:
            expected = a == b or SequenceMatcher(None, a, b).ratio() >= 0.86
            assert _fuzzy_token_equal(a, b) is expected


def test_resolve_reuses_norm_forms_across_large_corpus() -> None:
    """Fuzzy resolution across >512 corpus names must not thrash the norm cache."""
    from betdash.normalize.name_resolver import SackmannNameResolver

    names = [f"Surname{i} Player{i}" for i in range(600)]
    resolver = SackmannNameResolver(names)
    _norm_forms.cache_clear()
    for i in range(0, 20):
        resolver.resolve(f"Surname{i} Plyr{i}")
    assert _norm_forms.cache_info().hits > 0


def test_norm_forms_different_input_returns_different_result() -> None:
    assert _norm_forms("Ivanov Ivan") != _norm_forms("Petrov Petr")
