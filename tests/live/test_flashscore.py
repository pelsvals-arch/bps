from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from betdash.app import cli
from betdash.live.flashscore import (
    FlashscoreClient,
    FlashscoreError,
    tennis_live_state,
)

FIXTURES = Path(__file__).parent / "fixtures" / "flashscore"


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _client(handler, *, timeout: float = 10.0) -> FlashscoreClient:
    return FlashscoreClient(
        "http://sidecar.test",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        timeout=timeout,
    )


def test_match_details_parses_fixture():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_fixture("match_details_tennis.json"))

    payload = _client(handler).match_details("bq37KF2L")

    assert payload["id"] == "bq37KF2L"
    assert payload["home"]["name"]
    assert seen[0].url.path == "/matches/details"
    assert seen[0].url.params["match"] == "bq37KF2L"


def test_match_statistics_parses_fixture():
    payload = _client(
        lambda request: httpx.Response(200, json=_fixture("match_statistics_tennis.json"))
    ).match_statistics("bq37KF2L")

    assert payload["id"] == "bq37KF2L"
    assert payload["periods"][0]["groups"][0]["statistics"]


def test_matches_maps_day_offset_to_sidecar_day():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["sport"] == "tennis"
        assert request.url.params["day"] == "1"
        assert "day_offset" not in request.url.params
        return httpx.Response(200, json={"sport": {"slug": "tennis"}, "competitions": []})

    assert _client(handler).matches(day_offset=1)["competitions"] == []


def test_match_h2h_dedupes_repeated_sections():
    fixture = _fixture("match_h2h_tennis.json")
    raw_sections = fixture["sections"]
    assert len(raw_sections) > len(
        {json.dumps(section, sort_keys=True) for section in raw_sections}
    )

    payload = _client(lambda request: httpx.Response(200, json=fixture)).match_h2h("bq37KF2L")

    sections = payload["sections"]
    names = [section["name"] for section in sections]
    assert names.count("Head-to-head matches") == 1
    assert len(sections) < len(raw_sections)
    assert payload["section_count"] == len(sections)
    assert len({json.dumps(section, sort_keys=True) for section in sections}) == len(sections)


def test_http_400_maps_to_flashscore_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"error": "Invalid parameters: match: Missing data for required field."}
        )

    with pytest.raises(FlashscoreError) as info:
        _client(handler).match_details("bad")

    assert info.value.status == 400
    assert "Invalid parameters" in str(info.value)


def test_http_500_maps_to_flashscore_error_with_body_detail():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="upstream exploded")

    with pytest.raises(FlashscoreError) as info:
        _client(handler).live_matches()

    assert info.value.status == 500
    assert "upstream exploded" in str(info.value)


def test_timeout_is_retried_once():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(200, json=_fixture("match_details_tennis.json"))

    payload = _client(handler).match_details("bq37KF2L")

    assert payload["id"] == "bq37KF2L"
    assert len(calls) == 2


def test_connection_error_after_retry_maps_to_flashscore_error():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ConnectError("connection refused")

    with pytest.raises(FlashscoreError) as info:
        _client(handler).sports()

    assert len(calls) == 2
    assert info.value.status is None
    assert "request failed" in str(info.value)


def test_invalid_json_maps_to_flashscore_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>not json</html>")

    with pytest.raises(FlashscoreError) as info:
        _client(handler).sports()

    assert "invalid JSON" in str(info.value)


def test_non_retryable_httpx_error_maps_to_flashscore_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.UnsupportedProtocol("unsupported protocol")

    with pytest.raises(FlashscoreError) as info:
        _client(handler).sports()

    assert info.value.status is None
    assert "UnsupportedProtocol" in str(info.value)


def test_response_size_is_bounded(monkeypatch):
    monkeypatch.setattr("betdash.live.flashscore.MAX_RESPONSE_BYTES", 16)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"sports": list(range(100))})

    with pytest.raises(FlashscoreError) as info:
        _client(handler).sports()

    assert "exceeded" in str(info.value)


def test_tennis_live_state_from_live_update():
    updates = _fixture("live_updates_tennis.json")["updates"]

    state = tennis_live_state(updates[1])

    assert state["match_id"] == "bq37KF2L"
    assert state["players"] == {"home": None, "away": None}
    assert state["sets_won"] == {"home": 1, "away": None}
    assert state["sets"] == [{"set": "Set 2", "home": 0, "away": 0}]
    assert state["games"] == {"home": 0, "away": 0}
    assert state["points"] == {"home": "0", "away": "0"}
    assert state["serving"] == "away"


def test_tennis_live_state_tolerates_bare_update():
    updates = _fixture("live_updates_tennis.json")["updates"]

    state = tennis_live_state(updates[0])

    assert state["sets"] == []
    assert state["games"] == {"home": None, "away": None}
    assert state["points"] == {"home": "3", "away": "0"}
    assert state["serving"] == "away"


def test_tennis_live_state_reads_players_when_present():
    state = tennis_live_state({"id": "x", "home": {"name": "A"}, "away": "B"})

    assert state["players"] == {"home": "A", "away": "B"}


class _FakeFlashscoreClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def live_matches(self, sport: str) -> dict[str, Any]:
        self.calls.append(("live", sport))
        return {"match_count": 0, "competitions": []}

    def match_h2h(self, match_id: str) -> dict[str, Any]:
        self.calls.append(("h2h", match_id))
        return {"id": match_id, "section_count": 0, "sections": []}

    def rankings(self, sport: str) -> dict[str, Any]:
        self.calls.append(("rankings", sport))
        return {"rankings": []}


def test_flashscore_cli_match_section(monkeypatch):
    fake = _FakeFlashscoreClient()
    monkeypatch.setattr(cli, "_flashscore_client", lambda: fake)

    result = CliRunner().invoke(cli.app, ["flashscore", "--match", "abc", "--section", "h2h"])

    assert result.exit_code == 0
    assert fake.calls == [("h2h", "abc")]
    assert json.loads(result.output)["id"] == "abc"


def test_flashscore_cli_live(monkeypatch):
    fake = _FakeFlashscoreClient()
    monkeypatch.setattr(cli, "_flashscore_client", lambda: fake)

    result = CliRunner().invoke(cli.app, ["flashscore", "--live"])

    assert result.exit_code == 0
    assert fake.calls == [("live", "tennis")]
    assert json.loads(result.output)["match_count"] == 0


def test_flashscore_cli_reports_sidecar_error(monkeypatch):
    class _Broken:
        def live_matches(self, sport: str) -> dict[str, Any]:
            raise FlashscoreError("connection refused", status=None)

    monkeypatch.setattr(cli, "_flashscore_client", lambda: _Broken())

    result = CliRunner().invoke(cli.app, ["flashscore", "--live"])

    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload == {"error": "connection refused", "status": None}


def test_flashscore_cli_requires_a_selector(monkeypatch):
    monkeypatch.setattr(cli, "_flashscore_client", lambda: _FakeFlashscoreClient())

    result = CliRunner().invoke(cli.app, ["flashscore"])

    assert result.exit_code == 2
    assert "pass one of" in json.loads(result.output)["error"]


def test_dedupe_sections_returns_payload_unchanged():
    from betdash.live.flashscore import _dedupe_sections

    non_list = {"sections": "not-a-list"}
    assert _dedupe_sections(non_list) is non_list

    unique = {"sections": [{"a": 1}, {"b": 2}]}
    assert _dedupe_sections(unique) is unique


def test_request_creates_and_closes_owned_client(monkeypatch):
    import betdash.live.flashscore as flashscore

    closed = []

    class FakeClient:
        def __init__(self, timeout=None):
            self.timeout = timeout

        def close(self):
            closed.append(True)

    monkeypatch.setattr(flashscore.httpx, "Client", FakeClient)
    client = FlashscoreClient("http://sidecar.test")
    monkeypatch.setattr(
        client,
        "_fetch",
        lambda _client, url, path, params: (200, b'{"ok": true}', "application/json"),
    )

    assert client._request("/sports") == {"ok": True}
    assert closed == [True]


def test_non_object_json_maps_to_flashscore_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[1, 2])

    with pytest.raises(FlashscoreError) as info:
        _client(handler).sports()

    assert "unexpected JSON list" in str(info.value)


def test_endpoint_methods_delegate_to_request(monkeypatch):
    client = _client(lambda request: httpx.Response(200, json={}))
    calls = []
    monkeypatch.setattr(
        client, "_request", lambda path, params=None: calls.append((path, params)) or {}
    )

    assert client.live_updates() == {}
    assert client.match_point_by_point("m") == {}
    assert client.match_odds("m") == {}
    assert client.match_summary("m") == {}
    assert client.player_statistics("m") == {}
    assert client.search("q") == {}
    assert client.rankings() == {}

    assert calls == [
        ("/matches/live-updates", {"sport": "tennis"}),
        ("/matches/point-by-point", {"match": "m"}),
        ("/matches/odds", {"match": "m"}),
        ("/matches/summary", {"match": "m"}),
        ("/matches/player-statistics", {"match": "m"}),
        ("/search", {"query": "q"}),
        ("/rankings", {"sport": "tennis"}),
    ]
