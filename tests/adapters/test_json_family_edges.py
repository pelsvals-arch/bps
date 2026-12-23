"""Edge cases for the JSON-family adapters' parsing and delta handling."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx

import betdash.adapters.json_family as json_family_mod
from betdash.adapters.json_family import (
    JsonFamilyAdapter,
    _apply_deletions,
    _factor_id,
    _factors_by_event,
    _first_start,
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

HOST = "https://pari.test"
LINE_HOST = "https://line-pari.test"
START_TS = 1796659800


def _payload(*, events=None, factors=None, packet=None, extra=None):
    payload = {
        "sports": [
            {"id": 1, "kind": "sport", "name": "Теннис"},
            {"id": 77, "kind": "segment", "name": "ATP", "parentId": 1},
        ],
        "tournamentInfos": [{"id": 77, "caption": "ATP Tour"}],
        "events": (
            [{"id": "E1", "sportId": 77, "team1": "A", "team2": "B"}] if events is None else events
        ),
        "customFactors": (
            [{"e": "E1", "factors": [{"f": 921, "v": 2.0}, {"f": 923, "v": 1.5}]}]
            if factors is None
            else factors
        ),
    }
    if packet is not None:
        payload["packetVersion"] = packet
    if extra:
        payload.update(extra)
    return payload


def _resp(payload):
    """A response with a request attached, so raise_for_status() is usable."""

    return httpx.Response(200, json=payload, request=httpx.Request("GET", LINE_HOST))


class _QueueClient:
    """Minimal client returning canned responses in order."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, params=None, headers=None):
        self.calls.append((url, dict(params or {})))
        return self.responses.pop(0)


def _adapter() -> JsonFamilyAdapter:
    return JsonFamilyAdapter("pari", Settings(bookmaker_hosts={"pari": HOST}))


# --- parse_fixture defensive paths -----------------------------------------


def test_parse_fixture_skips_malformed_events_and_events_without_factors():
    payload = {
        "events": ["bad", {}, {"id": None}, {"id": "E1"}, {"id": "E2"}],
        "customFactors": [{"e": "E1", "factors": [{"f": 921, "v": 2.0}]}],
    }
    assert JsonFamilyAdapter("pari", Settings()).parse_fixture(payload) == []


def test_index_helpers_skip_malformed_rows():
    assert _sports_index("not-a-list") == {}
    assert _sports_index(["bad", {"id": 1, "name": "sport"}]) == {"1": {"id": 1, "name": "sport"}}
    assert _tournament_captions(None) == {}
    assert _tournament_captions(["bad", {"id": 2, "caption": "ATP"}]) == {"2": "ATP"}
    assert _factors_by_event("not-a-list") == {}
    assert _factors_by_event(["bad", {"e": 1, "factors": "not-a-list"}, {"e": 1}]) == {}


# --- fetch/discovery paths --------------------------------------------------


def test_fetch_snapshot_with_no_responding_line_host_degrades():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/urls.json":
            return httpx.Response(200, json=["//line-a.test", "//line-b.test"])
        return httpx.Response(503, json={"error": "offline"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = JsonFamilyAdapter("pari", Settings(bookmaker_hosts={"pari": HOST}), client=client)
    assert adapter.fetch_snapshot() == []
    health = adapter.health()
    assert health.status == "degraded"
    assert health.error_count == 1
    assert health.last_error == "no responding line host"


def test_non_dict_line_payload_is_rejected():
    adapter = _adapter()
    client = _QueueClient([_resp(["not", "a", "dict"])])
    assert adapter._fetch_from_endpoint(client, LINE_HOST) is None
    assert adapter._packet_versions == {}
    assert adapter._payload_cache == {}


def test_owned_client_is_reused_across_fetches(monkeypatch):
    real_client = httpx.Client
    clients: list[httpx.Client] = []

    def factory(*args, **kwargs) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/urls.json":
                return httpx.Response(200, json=["//line-pari.test"])
            return httpx.Response(200, json=_payload())

        client = real_client(transport=httpx.MockTransport(handler))
        clients.append(client)
        return client

    monkeypatch.setattr(json_family_mod.httpx, "Client", factory)
    adapter = JsonFamilyAdapter("pari", Settings(bookmaker_hosts={"pari": HOST}))
    assert len(adapter.fetch_snapshot()) == 2
    assert len(adapter.fetch_snapshot()) == 2
    # One persistent client: TLS handshakes are the expensive part of a poll.
    assert len(clients) == 1
    assert clients[0].is_closed is False


def test_owned_client_is_reset_after_failure(monkeypatch):
    real_client = httpx.Client
    clients: list[httpx.Client] = []
    state = {"fail_next": False}

    def factory(*args, **kwargs) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/urls.json":
                return httpx.Response(200, json=["//line-pari.test"])
            if state["fail_next"]:
                state["fail_next"] = False
                raise httpx.ConnectError("offline")
            return httpx.Response(200, json=_payload())

        client = real_client(transport=httpx.MockTransport(handler))
        clients.append(client)
        return client

    monkeypatch.setattr(json_family_mod.httpx, "Client", factory)
    adapter = JsonFamilyAdapter("pari", Settings(bookmaker_hosts={"pari": HOST}))
    assert len(adapter.fetch_snapshot()) == 2
    state["fail_next"] = True
    # A cached-host failure is recovered within the same poll: the client is
    # replaced and the adapter rediscovers.
    assert len(adapter.fetch_snapshot()) == 2
    assert clients[0].is_closed is True
    assert len(clients) == 2
    # The replacement client stays open for the next poll.
    assert len(adapter.fetch_snapshot()) == 2
    assert len(clients) == 2
    assert clients[1].is_closed is False


# --- packet version / cache behaviour --------------------------------------


def test_delta_payload_is_merged_into_cached_full_snapshot():
    adapter = _adapter()
    full = _resp(_payload(packet=10))
    delta = _resp(
        {
            "fromVersion": 10,
            "packetVersion": 11,
            "customFactors": [{"e": "E1", "factors": [{"f": 921, "v": 4.0}, {"f": 923, "v": 5.0}]}],
            "deleted": {"events": [999]},
        }
    )
    client = _QueueClient([full, delta])

    assert [
        (r.outcome, r.odds_decimal) for r in adapter._fetch_from_endpoint(client, LINE_HOST)
    ] == [
        ("p1", 2.0),
        ("p2", 1.5),
    ]
    rows = adapter._fetch_from_endpoint(client, LINE_HOST)
    assert [(r.outcome, r.odds_decimal) for r in rows] == [("p1", 4.0), ("p2", 5.0)]
    assert [call[1]["version"] for call in client.calls] == ["0", "10"]
    assert adapter._packet_versions[LINE_HOST] == 11
    assert adapter._payload_cache[LINE_HOST]["packetVersion"] == 11
    assert adapter._payload_cache[LINE_HOST]["events"] == [
        {"id": "E1", "sportId": 77, "team1": "A", "team2": "B"}
    ]


def test_full_snapshot_refresh_replaces_cached_payload():
    adapter = _adapter()
    client = _QueueClient(
        [
            _resp(_payload(packet=10)),
            _resp({"packetVersion": 11, "events": [], "customFactors": []}),
        ]
    )
    assert adapter._fetch_from_endpoint(client, LINE_HOST)
    assert adapter._fetch_from_endpoint(client, LINE_HOST) == []
    assert adapter._packet_versions[LINE_HOST] == 11
    assert adapter._payload_cache[LINE_HOST] == {
        "packetVersion": 11,
        "events": [],
        "customFactors": [],
    }


def test_unexpected_delta_shape_forces_full_refresh_next_call():
    adapter = _adapter()
    client = _QueueClient(
        [
            _resp(_payload(packet=10)),
            _resp({"events": []}),
            _resp(_payload(packet=20)),
        ]
    )
    assert adapter._fetch_from_endpoint(client, LINE_HOST)
    assert adapter._fetch_from_endpoint(client, LINE_HOST) == []
    assert adapter._packet_versions == {}
    assert adapter._payload_cache == {}
    assert adapter._fetch_from_endpoint(client, LINE_HOST)
    assert adapter._packet_versions[LINE_HOST] == 20


# --- scalar helpers ---------------------------------------------------------


def test_odds_helper_rejects_bools_bad_strings_and_unknown_types():
    assert _odds(True) is None
    assert _odds("abc") is None
    assert _odds(None) is None
    assert _odds("2,5") == 2.5
    assert _odds(0) is None


def test_factor_id_helper_accepts_ints_floats_and_numeric_strings():
    assert _factor_id(True) is None
    assert _factor_id(921) == 921
    assert _factor_id(921.9) == 921
    assert _factor_id(" 923 ") == 923
    assert _factor_id("-3") == -3
    assert _factor_id("abc") is None


def test_line_value_helper_skips_bools_and_bad_strings():
    assert _line_value({"p": True, "pt": "x", "param": "2,5"}) == 2.5
    assert _line_value({}) is None
    assert _line_value({"p": "nan"}) is None


def test_map_factor_missing_line_and_tennis_renames():
    assert _map_factor(927, {}, "tennis") is None
    assert _map_factor(9999, {"p": 1.5}, "tennis") is None
    assert _map_factor(930, {"p": 2.5}, "Теннис") == ("total_games", "over", 2.5)
    assert _map_factor(927, {"p": 2.5}, "Теннис") == ("game_handicap", "p1", 2.5)


def test_resolve_sport_league_handles_cycles_and_parent_shapes():
    cyclic = {"77": {"id": "77", "kind": "segment", "parentId": "77"}}
    assert _resolve_sport_league({"sportId": "77"}, cyclic, {}) == ("", "")

    list_parents = {
        "77": {"id": "77", "parentIds": [None, "1"]},
        "1": {"id": "1", "kind": "sport", "name": "Теннис"},
    }
    assert _resolve_sport_league({"sportId": "77"}, list_parents, {})[0] == "Теннис"

    scalar_parents = {
        "77": {"id": "77", "parentIds": "1"},
        "1": {"id": "1", "kind": "sport", "name": "Теннис"},
    }
    assert _resolve_sport_league({"sportId": "77"}, scalar_parents, {})[0] == "Теннис"

    no_parent = {"77": {"id": "77", "kind": "segment", "name": "ATP"}}
    assert _resolve_sport_league({"sportId": "77"}, no_parent, {}) == ("", "ATP")
    assert _resolve_sport_league({}, no_parent, {}) == ("", "")


def test_text_and_participants_helpers():
    assert _text({"title": "T"}) == "T"
    assert _text({"value": "V"}) == "V"
    assert _text({"other": "X"}) == ""
    assert _text(7) == ""
    assert _participants({"name": "A vs B"}) == ("A", "B")
    assert _participants({"title": "Solo"}) == ("Solo",)
    assert _participants({}) == ()


def test_parse_start_handles_bool_overflow_digits_and_bad_strings():
    expected = datetime.fromtimestamp(START_TS, timezone.utc)
    assert _parse_start(True) is None
    assert _parse_start(10**30) is None
    assert _parse_start(None) is None
    assert _parse_start("   ") is None
    assert _parse_start(str(START_TS)) == expected
    assert _parse_start("2026-12-01T14:00:00Z") == datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)
    assert _parse_start("bad-date") is None
    assert _first_start({"startTime": "bad", "startAt": START_TS}) == expected


def test_line_endpoints_handles_invalid_urls_and_nonstandard_ports():
    endpoints = _line_endpoints(
        [
            "http://[::1",  # malformed IPv6 literal -> InvalidURL
            "https://user@:80",  # resolves to an empty host
            "//line-a.test/some/path",
            "//line-a.test:8443/some/path",
        ],
        HOST,
    )
    assert endpoints == ["https://line-a.test", "https://line-a.test:8443"]


def test_string_values_walks_dicts_lists_and_ignores_scalars():
    assert _string_values("x") == ["x"]
    assert _string_values({"a": ["x", 1], "b": None}) == ["x"]
    assert _string_values(("y", "z")) == ["y", "z"]
    assert _string_values(42) == []


# --- delta merge helpers ----------------------------------------------------


def test_merge_delta_payload_merges_tables_and_preserves_other_keys():
    base = {"events": [{"id": 1}], "sports": [{"id": 1}], "packetVersion": 1}
    delta = {
        "events": [{"id": 2}],
        "sports": [{"id": 3}],
        "packetVersion": 2,
        "other": "value",
        "eventBlocks": "not-a-list",
    }
    merged = _merge_delta_payload(base, delta)
    assert merged["events"] == [{"id": 1}, {"id": 2}]
    assert merged["sports"] == [{"id": 1}, {"id": 3}]
    assert merged["packetVersion"] == 2
    assert merged["other"] == "value"
    assert merged["eventBlocks"] == "not-a-list"


def test_merge_delta_payload_applies_deleted_ids():
    merged = _merge_delta_payload({"events": [{"id": 1}, {"id": 2}]}, {"deleted": {"events": [1]}})
    assert merged["events"] == [{"id": 2}]


def test_apply_deletions_skips_bad_shapes_and_filters_known_tables():
    payload = {
        "events": [{"id": 1}, {"id": 2}],
        "customFactors": [{"e": 1}, {"e": 2}],
        "sports": [{"id": 1}],
    }
    deleted = {
        "events": [1],
        "customFactors": [2],
        "sports": "not-a-list",
        "unknown": [None, ""],
    }
    out = _apply_deletions(payload, deleted)
    assert out["events"] == [{"id": 2}]
    assert out["customFactors"] == [{"e": 1}]
    assert out["sports"] == [{"id": 1}]
    assert "unknown" not in out


def test_merge_rows_by_id_handles_custom_factors_and_general_tables():
    assert _merge_rows_by_id(None, [{"id": 1}], key="events") == [{"id": 1}]
    assert _merge_rows_by_id(
        [{"id": 1}, "bad", {"v": 1}, {"id": 2}],
        ["bad", {"id": 2, "v": 2}, {"v": 9}, {"id": 3}],
        key="events",
    ) == [{"id": 1}, {"id": 2, "v": 2}, {"id": 3}]
    assert _merge_rows_by_id(
        [{"e": 1, "v": 1}, "bad", {"e": 2}],
        ["bad", {"e": 1, "v": 9}, {"v": 3}],
        key="customFactors",
    ) == [{"e": 1, "v": 9}, {"e": 2}]
