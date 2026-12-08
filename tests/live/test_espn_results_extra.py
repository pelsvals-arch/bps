from __future__ import annotations

import io
import json
from datetime import datetime, timezone

import pytest

from betdash.live import espn_results
from betdash.live.espn_results import (
    RecentResult,
    _as_dt,
    _athlete_name,
    _format_set_score,
    _score_from_linescores,
    _score_from_notes,
    fetch_recent_results,
    ingest_recent_results,
    parse_scoreboard,
    store_results,
)


def _competition(**overrides: object) -> dict:
    value = {
        "id": "C1",
        "date": "2026-12-07T10:00:00Z",
        "status": {"type": {"completed": True}},
        "competitors": [
            {
                "winner": True,
                "athlete": {"displayName": "Winner W"},
                "linescores": [{"value": 6}, {"value": 4}],
            },
            {
                "winner": False,
                "athlete": {"displayName": "Loser L"},
                "linescores": [{"value": 3}, {"value": 2}],
            },
        ],
    }
    value.update(overrides)
    return value


def _payload(competitions: list[object], slug: str = "men-singles") -> dict:
    return {
        "events": [
            {
                "name": "Tournament",
                "groupings": [
                    {
                        "grouping": {"slug": slug, "displayName": "Singles"},
                        "competitions": competitions,
                    }
                ],
            }
        ]
    }


def test_datetime_helpers_reject_garbage_and_normalize_naive() -> None:
    assert _as_dt("") is None
    assert _as_dt("not-a-date") is None
    assert _as_dt("2026-12-07T10:00:00") == datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
    assert _as_dt("2026-12-07T10:00:00Z") == datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)


def test_athlete_name_handles_missing_and_non_mapping_athlete() -> None:
    assert _athlete_name({}) == ""
    assert _athlete_name({"athlete": "x"}) == ""
    assert _athlete_name({"athlete": {"fullName": "Full Name"}}) == "Full Name"


def test_set_score_formatting() -> None:
    assert _format_set_score("6") == "6"
    assert _format_set_score(7.0) == "7"
    assert _format_set_score(6.5) == "6.5"
    assert _format_set_score("x") == "0"


def test_score_from_linescores_rejects_bad_shapes_and_skips_missing_values() -> None:
    assert _score_from_linescores({}, {}) == ""
    assert _score_from_linescores({"linescores": "x"}, {"linescores": []}) == ""
    winner = {"linescores": [{"value": 6}, "bad", {"value": None}]}
    loser = {"linescores": [{"value": 4}]}
    assert _score_from_linescores(winner, loser) == "6-4"


def test_score_from_notes_requires_a_list_and_a_match() -> None:
    assert _score_from_notes("no") == ""
    assert _score_from_notes([{"text": "no score here"}]) == ""
    assert _score_from_notes([None, {"text": "retired 6-4 3-2"}]) == "6-4 3-2"


def test_parse_scoreboard_skips_malformed_entries() -> None:
    competitions = [
        "bad",
        _competition(status={"type": {"completed": False}}),
        _competition(competitors=[{"winner": True}, {"winner": True}]),
        _competition(
            competitors=[
                {"winner": True, "athlete": {"displayName": "TBD"}},
                {"winner": False, "athlete": {"displayName": "B"}},
            ]
        ),
        _competition(
            competitors=[
                {"winner": True, "athlete": {}},
                {"winner": False, "athlete": {"displayName": "B"}},
            ]
        ),
        _competition(id=""),
        _competition(date=None),
        _competition(
            competitors=[
                {"winner": True, "athlete": {"displayName": "A"}, "linescores": []},
                {"winner": False, "athlete": {"displayName": "B"}, "linescores": []},
            ]
        ),
    ]
    payload = {
        "events": [
            "bad",
            {
                "name": "T",
                "groupings": [
                    "bad",
                    {"grouping": {"slug": "mixed-doubles"}, "competitions": competitions},
                ],
            },
            {
                "name": "T",
                "groupings": [{"grouping": {"slug": "men-singles"}, "competitions": competitions}],
            },
        ]
    }
    assert parse_scoreboard(payload) == []


def test_parse_scoreboard_reads_completed_singles_match() -> None:
    payload = _payload([_competition()])

    rows = parse_scoreboard(payload, tour="atp")

    assert len(rows) == 1
    row = rows[0]
    assert row.event_uid == "espn:C1"
    assert row.league == "Tournament · Singles"
    assert row.participant_a == "Winner W"
    assert row.participant_b == "Loser L"
    assert row.score == "6-3 4-2"


def test_fetch_recent_results_dedupes_sorts_and_survives_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fake_urlopen(url: str, timeout: int):
        calls.append(url)
        if "atp" in url and "20261206" in url:
            raise OSError("down")
        if "wta" in url:
            return io.BytesIO(
                json.dumps(_payload([_competition(id="2", date="2026-12-05T10:00:00Z")])).encode()
            )
        return io.BytesIO(json.dumps(_payload([_competition(id="1")])).encode())

    monkeypatch.setattr(espn_results, "urlopen", fake_urlopen)
    rows = fetch_recent_results(
        days=2, tours=("atp", "wta"), today=datetime(2026, 12, 7, tzinfo=timezone.utc)
    )

    assert [row.event_uid for row in rows] == ["espn:2", "espn:1"]
    assert len(calls) == 4
    assert all(row.start_at.tzinfo is not None for row in rows)


def test_store_results_counts_stored_and_duplicates() -> None:
    class Repo:
        def __init__(self) -> None:
            self.events = []
            self.saved = []

        def upsert_canonical_event(self, event) -> None:
            self.events.append(event)

        def save_result(self, *, event_uid, result) -> bool:
            self.saved.append((event_uid, result))
            return event_uid == "espn:1"

    row = RecentResult(
        event_uid="espn:1",
        start_at=datetime(2026, 12, 7, 12, tzinfo=timezone.utc),
        league="L",
        participant_a="A",
        participant_b="B",
        score="6-4 6-4",
    )
    duplicate = RecentResult(
        event_uid="espn:2",
        start_at=datetime(2026, 12, 7, 12, tzinfo=timezone.utc),
        league="L",
        participant_a="A",
        participant_b="B",
        score="6-4 6-4",
    )
    repo = Repo()

    report = store_results(repo, [row, duplicate])

    assert report == {"fetched": 2, "stored": 1, "duplicates": 1}
    assert len(repo.events) == 2
    assert repo.events[0].event_uid == "espn:1"


def test_ingest_recent_results_delegates(monkeypatch: pytest.MonkeyPatch) -> None:
    row = RecentResult(
        event_uid="espn:9",
        start_at=datetime(2026, 12, 7, 12, tzinfo=timezone.utc),
        league="L",
        participant_a="A",
        participant_b="B",
        score="6-4 6-4",
    )
    monkeypatch.setattr(espn_results, "fetch_recent_results", lambda **kwargs: [row])

    class Repo:
        def upsert_canonical_event(self, event) -> None:
            pass

        def save_result(self, *, event_uid, result) -> bool:
            return True

    assert ingest_recent_results(Repo()) == {"fetched": 1, "stored": 1, "duplicates": 0}
