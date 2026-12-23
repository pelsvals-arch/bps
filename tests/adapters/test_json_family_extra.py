from __future__ import annotations

import httpx
import pytest

from betdash.adapters.json_family import (
    JsonFamilyAdapter,
    _apply_deletions,
    _factor_id,
    _factors_by_event,
    _line_endpoints,
    _line_value,
    _map_factor,
    _merge_delta_payload,
    _merge_rows_by_id,
    _odds,
    _parse_start,
    _participants,
    _resolve_sport_league,
    _sports_index,
    _string_values,
    _text,
    _tournament_captions,
)
from betdash.config import Settings


def _adapter(**kwargs: object) -> JsonFamilyAdapter:
    return JsonFamilyAdapter("fonbet", Settings(), **kwargs)  # type: ignore[arg-type]


class _Response:
    def __init__(self, payload: object, status: int = 200) -> None:
        self._payload = payload
        self.status_code = status
        self.headers: dict[str, str] = {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", "https://example.test")
            raise httpx.HTTPStatusError(
                "boom", request=request, response=httpx.Response(self.status_code, request=request)
            )

    def json(self) -> object:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _Client:
    def __init__(self, responses: list[_Response]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []
        self.closed = False

    def get(self, url: str, **kwargs: object) -> _Response:
        self.calls.append((url, dict(kwargs)))
        return self.responses.pop(0)

    def close(self) -> None:
        self.closed = True


def test_parse_fixture_skips_malformed_events() -> None:
    payload = {
        "events": [
            "bad",
            {"id": None},
            {"id": "1"},
            {"id": "2", "sportId": "10"},
        ],
        "customFactors": [
            {"e": "2", "factors": [{"f": 921, "v": 1.5}]},
        ],
        "sports": [{"id": "10", "kind": "sport", "name": "Теннис"}],
    }
    assert _adapter().parse_fixture(payload) == []


def test_fetch_snapshot_keeps_own_client_for_reuse(monkeypatch: pytest.MonkeyPatch) -> None:
    discovery = {"line": ["//line-x.example.test"]}
    client = _Client([_Response(discovery), _Response({"events": []})])

    def fake_client(**kwargs: object) -> _Client:
        return client

    monkeypatch.setattr("betdash.adapters.json_family.httpx.Client", fake_client)
    rows = _adapter().fetch_snapshot()

    assert rows == []
    # Successful polls keep the client so the next poll reuses the connection.
    assert client.closed is False


def test_fetch_snapshot_reports_when_no_discovered_host_responds() -> None:
    client = _Client(
        [
            _Response({"line": ["//line-x.example.test"]}),
            _Response({"error": "nope"}, status=500),
        ]
    )
    adapter = _adapter(client=client)

    assert adapter.fetch_snapshot() == []
    assert adapter.health().status == "degraded"
    assert adapter.health().last_error == "no responding line host"


def test_fetch_from_endpoint_delta_branches() -> None:
    endpoint = "https://line-x.example.test"
    adapter = _adapter(client=_Client([]))
    adapter._packet_versions[endpoint] = 5
    adapter._payload_cache[endpoint] = {"events": [], "packetVersion": 4}

    merged = adapter._fetch_from_endpoint(
        _Client([_Response({"fromVersion": 4, "packetVersion": 6, "events": []})]), endpoint
    )
    assert merged == []
    assert adapter._packet_versions[endpoint] == 6

    refreshed = adapter._fetch_from_endpoint(
        _Client([_Response({"packetVersion": 7, "events": []})]), endpoint
    )
    assert refreshed == []
    assert adapter._packet_versions[endpoint] == 7

    unexpected = adapter._fetch_from_endpoint(
        _Client([_Response({"events": [], "weird": True})]), endpoint
    )
    assert unexpected == []
    assert endpoint not in adapter._packet_versions
    assert endpoint not in adapter._payload_cache


def test_fetch_from_endpoint_non_dict_payload_resets_cache() -> None:
    endpoint = "https://line-x.example.test"
    adapter = _adapter(client=_Client([]))
    adapter._packet_versions[endpoint] = 5
    adapter._payload_cache[endpoint] = {"packetVersion": 4}

    assert adapter._fetch_from_endpoint(_Client([_Response([1, 2])]), endpoint) is None
    assert endpoint not in adapter._packet_versions
    assert endpoint not in adapter._payload_cache


def test_index_builders_skip_non_mapping_rows() -> None:
    assert _sports_index([1, {"id": "S1"}]) == {"S1": {"id": "S1"}}
    assert _sports_index("bad") == {}
    assert _tournament_captions([1, {"id": "T1", "caption": "League"}]) == {"T1": "League"}
    assert _tournament_captions(None) == {}
    assert _factors_by_event(
        [1, {"e": "E1", "factors": "bad"}, {"e": "E1", "factors": [{"f": 1}]}]
    ) == {"E1": [{"f": 1}]}
    assert _factors_by_event(None) == {}


def test_odds_and_factor_id_reject_invalid_values() -> None:
    assert _odds(True) is None
    assert _odds("bad") is None
    assert _odds("1,5") == 1.5
    assert _odds(1.0) is None
    assert _odds(None) is None

    assert _factor_id(True) is None
    assert _factor_id(2.0) == 2
    assert _factor_id("-3") == -3
    assert _factor_id("x") is None


def test_line_value_handles_booleans_bad_strings_and_none() -> None:
    assert _line_value({"p": True, "pt": "bad", "param": 2.5}) == 2.5
    assert _line_value({"p": "3,5"}) == 3.5
    assert _line_value({}) is None


def test_map_factor_requires_a_line_and_remaps_tennis_markets() -> None:
    assert _map_factor(930, {"p": None}, "tennis") is None
    assert _map_factor(930, {"p": 22.5}, "Tennis") == ("total_games", "over", 22.5)
    assert _map_factor(927, {"p": 1.5}, "теннис") == ("game_handicap", "p1", 1.5)
    assert _map_factor(1848, {"p": 2050}, "tennis") == ("total_games", "over", 20.5)
    assert _map_factor(999, {"p": 1}, "tennis") is None


def test_resolve_sport_league_walks_parents_and_breaks_cycles() -> None:
    sports = {
        "S1": {"id": "S1", "parentId": "S2"},
        "S2": {"id": "S2", "parentId": "S1"},
    }
    captions = {"S1": "League"}
    assert _resolve_sport_league({"sportId": "S1"}, sports, captions) == ("", "League")

    sports["S2"] = {"id": "S2", "kind": "sport", "name": "Tennis"}
    assert _resolve_sport_league({"sportId": "S1"}, sports, captions) == ("Tennis", "League")

    sports["S1"] = {"id": "S1", "parentIds": "S2"}
    assert _resolve_sport_league({"sportId": "S1"}, sports, captions) == ("Tennis", "League")

    sports["S1"] = {"id": "S1", "parentIds": ["S2"]}
    assert _resolve_sport_league({"sportId": "S1"}, sports, captions) == ("Tennis", "League")

    sports["S1"] = {"id": "S1"}
    assert _resolve_sport_league({"sportId": "S1"}, sports, captions) == ("", "League")


def test_text_reads_mapping_values() -> None:
    assert _text("  x  ") == "x"
    assert _text({"name": " A "}) == "A"
    assert _text({"title": "B"}) == "B"
    assert _text({"value": "C"}) == "C"
    assert _text({"other": "D"}) == ""
    assert _text(5) == ""


def test_participants_falls_back_to_event_name() -> None:
    assert _participants({"team1": "A", "team2": "B"}) == ("A", "B")
    assert _participants({"name": "A - B"}) == ("A", "B")
    assert _participants({"name": "A vs B"}) == ("A", "B")
    assert _participants({"name": "A"}) == ("A",)
    assert _participants({}) == ()


def test_parse_start_handles_every_input_shape() -> None:
    assert _parse_start(True) is None
    assert _parse_start(1e300) is None
    assert _parse_start(1700000000) is not None
    assert _parse_start(1700000000000) is not None
    assert _parse_start(object()) is None
    assert _parse_start("   ") is None
    assert _parse_start("1700000000") is not None
    assert _parse_start("2026-01-01T00:00:00Z") is not None
    assert _parse_start("not-a-date") is None


def test_line_endpoints_filters_and_keeps_ports() -> None:
    base = "https://pari.ru"
    endpoints = _line_endpoints(
        {
            "line": [
                "//line-a.example.ru",
                "//clientsapi.example.ru",
                "//other.example.ru",
                "https://line-b.example.ru:8443/x",
                "https://line-a.example.ru",
            ],
            "bad": ["http://[::1"],
        },
        base,
    )
    assert endpoints == [
        "https://line-a.example.ru",
        "https://line-b.example.ru:8443",
    ]


def test_line_endpoints_without_host_is_empty() -> None:
    assert _line_endpoints({"line": "//"}, "https://pari.ru") == []


def test_line_endpoints_skips_relative_urls_without_host() -> None:
    endpoints = _line_endpoints(["relative/path", "https://line.example.ru/x"], "")
    assert endpoints == ["https://line.example.ru"]


def test_string_values_walks_containers() -> None:
    assert _string_values("a") == ["a"]
    assert _string_values({"x": ["b", {"y": "c"}], "z": 1}) == ["b", "c"]
    assert _string_values(5) == []


def test_merge_delta_payload_merges_lists_and_applies_deletions() -> None:
    base = {
        "events": [{"id": "1", "name": "one"}],
        "customFactors": [{"e": "1", "factors": [{"f": 1}]}],
        "packetVersion": 1,
    }
    delta = {
        "events": [{"id": "2", "name": "two"}],
        "customFactors": [{"e": "2", "factors": [{"f": 2}]}],
        "deleted": {"customFactors": ["1"], "events": ["1"]},
        "sports": [{"id": "S"}],
        "packetVersion": 2,
    }

    merged = _merge_delta_payload(base, delta)

    assert merged["packetVersion"] == 2
    event_ids = sorted(row["id"] for row in merged["events"])
    assert event_ids == ["2"]
    factor_ids = sorted(row["e"] for row in merged["customFactors"])
    assert factor_ids == ["2"]


def test_apply_deletions_skips_bad_tables_and_empty_id_sets() -> None:
    payload = {"events": [{"id": "1"}], "customFactors": [{"e": "1"}]}
    assert _apply_deletions(payload, {"events": "bad"}) == payload
    assert _apply_deletions(payload, {"events": [None, ""]}) == payload
    kept = _apply_deletions(payload, {"events": ["2"]})
    assert kept["events"] == [{"id": "1"}]
    removed = _apply_deletions(payload, {"events": ["1"]})
    assert removed["events"] == []


def test_merge_rows_by_id_handles_both_tables_and_non_list_base() -> None:
    factors = _merge_rows_by_id(
        [1, {"e": "1", "factors": [{"f": 1}]}],
        ["bad", {"e": "1", "factors": [{"f": 9}]}, {"e": "2"}],
        key="customFactors",
    )
    assert sorted(row["e"] for row in factors) == ["1", "2"]
    assert factors[0]["factors"] == [{"f": 9}]

    events = _merge_rows_by_id(None, [{"id": "1"}, 5, {"id": "2"}], key="events")
    assert sorted(row["id"] for row in events) == ["1", "2"]


def test_merge_rows_by_id_skips_rows_without_identity() -> None:
    merged = _merge_rows_by_id(
        [1, {"name": "no-id"}, {"id": "a", "v": 1}],
        ["bad", {"name": "delta-no-id"}, {"id": "a", "v": 2}, {"id": "b"}],
        key="events",
    )
    assert merged == [{"id": "a", "v": 2}, {"id": "b"}]
