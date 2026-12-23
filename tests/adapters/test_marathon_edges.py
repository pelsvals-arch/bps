"""Edge cases for the Marathon SSR and event-line JSON adapters."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from lxml import html as lxml_html

import betdash.adapters.marathon as marathon_mod
from betdash.adapters.marathon import (
    MarathonAdapter,
    _balanced_json,
    _collect_events,
    _extract_embedded_events,
    _is_unrecognized_or_blocked,
    _json_league,
    _json_objects_from_script,
    _json_outcome,
    _json_participants,
    _outcome_from_key,
    _outcome_from_text,
    _parse_odds,
    _parse_start,
    _participants,
    _price_to_decimal,
    _selection_line,
    _text,
)
from betdash.config import Settings

FIXTURE_HTML = (Path(__file__).parent / "fixtures/marathon_ssr.html").read_text(encoding="utf-8")
HOST = "https://marathon.test"
JSON_PATH = "/eag/event-line/api/v1/main/sports/events"
START_TS = 1796659800


def _event(**updates):
    event = {
        "eventId": "E1",
        "sportCode": "tennis",
        "members": {"1": {"name": "Alice"}, "2": {"name": "Bob"}},
        "markets": {
            "m1": {
                "model": "MTCH_R",
                "selections": {
                    "s1": {"name": "Alice", "coeff": {"price": "2.00"}},
                    "s2": {"name": "Bob", "coeff": {"price": "3.00"}},
                },
            }
        },
    }
    event.update(updates)
    return event


def _payload(*events):
    return {"items": [{"name": "Tennis", "sportCode": "tennis", "events": list(events)}]}


@pytest.fixture
def make_adapter():
    clients: list[httpx.Client] = []

    def factory(handler, host: str = HOST) -> MarathonAdapter:
        client = httpx.Client(transport=httpx.MockTransport(handler))
        clients.append(client)
        return MarathonAdapter(Settings(bookmaker_hosts={"marathon": host}), client=client)

    yield factory

    for client in clients:
        client.close()


# --- parse_json defensive paths -------------------------------------------


def test_parse_json_skips_malformed_items_events_and_unsupported_sports():
    payload = {
        "items": [
            "not-a-dict",
            {
                "name": "Tennis",
                "events": [
                    None,
                    "bad",
                    {"eventId": ""},
                    {"eventId": "E2", "sportCode": "football"},
                    _event(),
                ],
            },
        ]
    }
    rows = MarathonAdapter(Settings()).parse_json(payload)
    assert [(r.source_event_id, r.outcome) for r in rows] == [("E1", "p1"), ("E1", "p2")]


def test_parse_json_skips_unknown_markets_selections_and_prices():
    event = _event(
        markets={
            "bad": "not-a-market",
            "unsupported": {
                "model": "MTCH_DC",
                "selections": {"s": {"name": "Alice", "coeff": {"price": "2.0"}}},
            },
            "m1": {
                "model": "MTCH_R",
                "selections": {
                    "bad": "not-a-selection",
                    "no-outcome": {"name": "Nobody", "coeff": {"price": "2.0"}},
                    "no-price": {"name": "Alice", "coeff": {}},
                    "ok": {"name": "Bob", "coeff": {"price": {"n": 1, "d": 2}}},
                },
            },
        }
    )
    rows = MarathonAdapter(Settings()).parse_json(_payload(event))
    assert [(r.outcome, r.odds_decimal) for r in rows] == [("p2", 1.5)]


def test_parse_json_deduplicates_identical_selections():
    event = _event(
        markets={
            "m1": {
                "model": "MTCH_R",
                "selections": {
                    "s1": {"name": "Alice", "coeff": {"price": "2.00"}},
                    "s2": {"name": "Alice", "coeff": {"price": "2.00"}},
                },
            }
        }
    )
    assert len(MarathonAdapter(Settings()).parse_json(_payload(event))) == 1


def test_parse_json_handicap_without_any_lines_keeps_none():
    event = _event(
        markets={
            "m1": {
                "model": "MTCH_HB",
                "selections": {
                    "s1": {"name": "Alice to win", "coeff": {"price": "2.0"}},
                    "s2": {"name": "Bob to win", "coeff": {"price": "3.0"}},
                },
            }
        }
    )
    rows = MarathonAdapter(Settings()).parse_json(_payload(event))
    assert [(r.outcome, r.line) for r in rows] == [("p1", None), ("p2", None)]


def test_parse_json_skips_incomplete_handicap_pair():
    event = _event(
        markets={
            "m1": {
                "model": "MTCH_HB",
                "selections": {"s1": {"name": "1 (+1.5)", "coeff": {"price": "2.0"}}},
            }
        }
    )
    assert MarathonAdapter(Settings()).parse_json(_payload(event)) == []


def test_parse_json_totals_pair_uses_plain_line():
    event = _event(
        markets={
            "m1": {
                "model": "MTCH_TTLG",
                "selections": {
                    "s1": {"name": "Больше (2.5)", "coeff": {"price": "2.0"}},
                    "s2": {"name": "Меньше (2.5)", "coeff": {"price": "1.8"}},
                },
            }
        }
    )
    rows = MarathonAdapter(Settings()).parse_json(_payload(event))
    assert [(r.outcome, r.line, r.odds_decimal) for r in rows] == [
        ("over", 2.5, 2.0),
        ("under", 2.5, 1.8),
    ]


# --- fetch paths -----------------------------------------------------------


def test_json_endpoint_is_preferred_over_ssr(make_adapter):
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        assert request.headers["x-pan-source"] == "REDESIGN_WEB"
        return httpx.Response(200, json=_payload(_event()))

    adapter = make_adapter(handler)
    rows = adapter.fetch_snapshot()
    assert [(r.source_event_id, r.outcome) for r in rows] == [("E1", "p1"), ("E1", "p2")]
    assert paths == [JSON_PATH]
    assert adapter.health().status == "ok"


def test_json_endpoint_without_items_falls_back_to_ssr(make_adapter):
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == JSON_PATH:
            return httpx.Response(200, json={"version": 1})
        return httpx.Response(200, text=FIXTURE_HTML)

    adapter = make_adapter(handler)
    rows = adapter.fetch_snapshot()
    assert len(rows) == 2
    assert paths == [JSON_PATH, "/su/"]
    assert adapter.health().status == "ok"


def test_malformed_json_endpoint_falls_back_to_ssr(make_adapter):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == JSON_PATH:
            return httpx.Response(200, text="<html>not json</html>")
        return httpx.Response(200, text=FIXTURE_HTML)

    adapter = make_adapter(handler)
    assert len(adapter.fetch_snapshot()) == 2
    assert adapter.health().status == "ok"


def test_owned_client_is_reused_across_fetches(monkeypatch):
    real_client = httpx.Client
    clients: list[httpx.Client] = []

    def factory(*args, **kwargs) -> httpx.Client:
        client = real_client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"items": []}))
        )
        clients.append(client)
        return client

    monkeypatch.setattr(marathon_mod.httpx, "Client", factory)
    adapter = MarathonAdapter(Settings(bookmaker_hosts={"marathon": HOST}))
    adapter.fetch_snapshot()
    adapter.fetch_snapshot()
    assert len(clients) == 1
    assert clients[0].is_closed is False


def test_owned_client_is_reset_after_failure(monkeypatch):
    real_client = httpx.Client
    clients: list[httpx.Client] = []
    state = {"fail": False}

    def factory(*args, **kwargs) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            if state["fail"]:
                raise httpx.ConnectError("offline")
            return httpx.Response(200, json={"items": []})

        client = real_client(transport=httpx.MockTransport(handler))
        clients.append(client)
        return client

    monkeypatch.setattr(marathon_mod.httpx, "Client", factory)
    adapter = MarathonAdapter(Settings(bookmaker_hosts={"marathon": HOST}))
    adapter.fetch_snapshot()
    state["fail"] = True
    adapter.fetch_snapshot()
    assert clients[0].is_closed is True
    state["fail"] = False
    adapter.fetch_snapshot()
    assert len(clients) == 2
    assert clients[1].is_closed is False


# --- SSR parsing helpers ---------------------------------------------------


def test_parse_fixture_skips_empty_ids_and_duplicate_prices():
    html = """<html><body>
      <div data-event-treeid="" data-sport="tennis"
           data-selection-price="2.0" data-selection-key="E2@Match_Result.1"></div>
      <div data-event-treeid="E1" data-sport="tennis" data-event-name="Alice vs Bob">
        <span data-selection-price="2.0" data-selection-key="E1@Match_Result.1">1</span>
        <span data-selection-price="2.0" data-selection-key="E1@Match_Result.1">1</span>
      </div>
    </body></html>"""
    rows = MarathonAdapter(Settings()).parse_fixture(html)
    assert [(r.source_event_id, r.outcome, r.odds_decimal) for r in rows] == [("E1", "p1", 2.0)]


def test_extract_prices_falls_back_to_text_and_node_attributes():
    html = """<html><body>
      <div data-event-treeid="E1" data-sport="tennis">
        <span data-selection-price="bad" data-selection-key="E1@Match_Result.2">2</span>
        <span data-selection-price="3.0" data-selection-key="E1@Match_Result.9">home</span>
      </div>
      <div data-event-treeid="E2" data-sport="tennis"
           data-selection-price="4.0" data-selection-key="E2@Match_Result.3">away</div>
    </body></html>"""
    rows = MarathonAdapter(Settings()).parse_fixture(html)
    assert {(r.source_event_id, r.outcome, r.odds_decimal) for r in rows} == {
        ("E1", "p1", 3.0),
        ("E2", "p2", 4.0),
    }


def test_outcome_from_key_and_text():
    assert _outcome_from_key("", "E1") is None
    assert _outcome_from_key("E1_Match_Result_1", "E1") == "p1"
    assert _outcome_from_key("E1@Result.3", "E1") == "p2"
    assert _outcome_from_text(lxml_html.fromstring("<span>p1</span>")) == "p1"
    assert _outcome_from_text(lxml_html.fromstring("<span>2</span>")) == "p2"
    assert _outcome_from_text(lxml_html.fromstring("<span>away</span>")) == "p2"
    assert _outcome_from_text(lxml_html.fromstring("<span>maybe</span>")) is None


def test_parse_start_handles_all_value_shapes():
    expected = datetime.fromtimestamp(START_TS, timezone.utc)
    assert _parse_start(True) is None
    assert _parse_start(START_TS) == expected
    assert _parse_start(START_TS * 1000) == expected
    assert _parse_start(10**30) is None
    assert _parse_start(None) is None
    assert _parse_start({}) is None
    assert _parse_start("   ") is None
    assert _parse_start(str(START_TS)) == expected
    assert _parse_start("2026-12-01T14:00:00Z") == datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)
    assert _parse_start("not-a-date") is None


def test_parse_odds_accepts_comma_decimals_and_rejects_invalid_values():
    assert _parse_odds("2,5") == 2.5
    assert _parse_odds("abc") is None
    assert _parse_odds("nan") is None
    assert _parse_odds("inf") is None
    assert _parse_odds("1.0") is None


def test_participants_helper_fallbacks():
    node = lxml_html.fromstring("<div data-event-name='Fallback Name'></div>")
    assert _participants({"participants": [{"name": "A"}, "B", None, {"name": ""}]}, node) == (
        "A",
        "B",
    )
    assert _participants({"competitors": [{"name": "C"}]}, node) == ("C",)
    assert _participants({"team1": "Home"}, node) == ("Home",)
    assert _participants({"name": "A vs B"}, node) == ("A", "B")
    assert _participants({"name": "Solo"}, node) == ("Solo",)
    assert _participants({}, node) == ("Fallback Name",)


# --- JSON metadata helpers -------------------------------------------------


def test_json_participants_handles_members_home_away_and_names():
    assert _json_participants(
        {
            "members": {
                "2": {"name": "B"},
                "1": {"name": "A"},
                "3": "not-a-dict",
                "x": {"name": "X"},
                "4": {},
            }
        }
    ) == ("A", "B", "X")
    assert _json_participants(
        {"homeTeam": "not-a-dict", "awayTeam": {"members": [{"name": "A"}]}}
    ) == ("A",)
    assert _json_participants(
        {
            "homeTeam": {"members": [{"name": "H"}]},
            "awayTeam": {"members": [{"name": "A"}]},
        }
    ) == ("H", "A")
    assert _json_participants({"name": "A - B"}) == ("A", "B")
    assert _json_participants({"name": "Solo"}) == ("Solo",)
    assert _json_participants({}) == ()


def test_json_league_and_price_helpers():
    assert _json_league({"seo": {"tournament": {"name": "ATP"}}}) == "ATP"
    assert _json_league({"header": "tennis. ATP Masters"}) == "ATP Masters"
    assert _json_league({"header": "ATP"}) == "ATP"
    assert _json_league({}) == ""
    assert _price_to_decimal({"n": 1, "d": 2}) == 1.5
    assert _price_to_decimal({"n": 1}) is None
    assert _price_to_decimal({"n": "x", "d": 2}) is None
    assert _price_to_decimal({"n": 1, "d": 0}) is None
    assert _price_to_decimal("2.5") == 2.5
    assert _text(42) == "42"


def test_selection_line_variants():
    assert _selection_line("match_winner", "1 (2.5)") is None
    assert _selection_line("total_games", "Больше (2.5)") == 2.5
    assert _selection_line("total_games", "Меньше 2,5") == 2.5
    assert _selection_line("total_games", "no number") is None


def test_json_outcome_match_winner_variants():
    assert _json_outcome("match_winner", "Ничья") == "draw"
    assert _json_outcome("match_winner", "x") == "draw"
    assert _json_outcome("match_winner", "Alice", ("Alice", "Bob")) == "p1"
    assert _json_outcome("match_winner", "Bob", ("Alice", "Bob")) == "p2"
    assert _json_outcome("match_winner", "Al Bobby", ("Al", "Bobby")) == "p2"
    assert _json_outcome("match_winner", "Al Bo", ("Al", "Bo")) is None
    assert _json_outcome("match_winner", "Победа 1") == "p1"
    assert _json_outcome("match_winner", "Победа 2") == "p2"
    assert _json_outcome("match_winner", "1") == "p1"
    assert _json_outcome("match_winner", "п2") == "p2"
    assert _json_outcome("match_winner", "who knows") is None


def test_json_outcome_handicap_and_totals_variants():
    assert _json_outcome("spread", "1 (-2.5)") == "p1"
    assert _json_outcome("spread", "2 (+2.5)") == "p2"
    assert _json_outcome("spread", "Alice (-2.5)", ("Alice", "Bob")) == "p1"
    assert _json_outcome("spread", "Bob (+2.5)", ("Alice", "Bob")) == "p2"
    assert _json_outcome("spread", "unknown", ()) is None
    assert _json_outcome("total_points", "Больше 2.5") == "over"
    assert _json_outcome("total_points", "under 2.5") == "under"
    assert _json_outcome("total_points", "unknown") is None
    assert _json_outcome("unknown", "1") is None


# --- embedded SSR JSON helpers ---------------------------------------------


def test_balanced_json_handles_escaped_quotes_and_unbalanced_input():
    source = r'{"a": "he said \"hi\""}TRAILING'
    assert _balanced_json(source, 0) == r'{"a": "he said \"hi\""}'
    assert _balanced_json('{"a": 1', 0) is None


def test_json_objects_from_script_handles_invalid_and_fallback_blobs():
    assert _json_objects_from_script("var x = 1;") == []
    assert _json_objects_from_script('window.__INIT_DATA__ = {"a": 1;') == []
    assert _json_objects_from_script('window.__INIT_DATA__ = {"a": };') == []
    objects = _json_objects_from_script(
        'window.__INIT_DATA__ = {"events": {"E1": {"id": "E1", "sport": "tennis"}}};'
    )
    assert objects == [{"events": {"E1": {"id": "E1", "sport": "tennis"}}}]
    fallback = _json_objects_from_script('var data = {"events": {"E2": {"id": "E2"}}};')
    assert fallback == [{"events": {"E2": {"id": "E2"}}}]
    assert _json_objects_from_script('var data = {"events": {"E3": }};') == []


def test_collect_events_walks_event_lists():
    merged: dict[str, dict] = {}
    _collect_events({"events": [{"id": "E1", "sport": "tennis"}, "bad"]}, merged)
    assert merged["E1"]["sport"] == "tennis"


def test_extract_embedded_events_skips_blank_scripts():
    doc = lxml_html.fromstring(
        "<html><script>   </script>"
        '<script>var d = {"events": {"E5": {"id": "E5", "sport": "tennis"}}};</script></html>'
    )
    assert _extract_embedded_events(doc)["E5"]["sport"] == "tennis"
    empty = lxml_html.fromstring("<html><script>   </script></html>")
    assert _extract_embedded_events(empty) == {}


def test_unrecognized_or_blocked_html_detection():
    assert _is_unrecognized_or_blocked("<html><body>captcha</body></html>") is True
    assert _is_unrecognized_or_blocked("") is True  # lxml cannot parse an empty document
    assert _is_unrecognized_or_blocked("<html>marathonbet line</html>") is False


def test_parse_json_serializes_embedded_metadata_from_fixture():
    # Guard against regressions in the fixture-driven path while exercising the
    # JSON event-line parser with a payload that mirrors the redesigned site.
    payload = _payload(
        {
            "eventId": "E9",
            "sportCode": "tennis",
            "live": True,
            "displayTime": "2026-12-01T14:00:00Z",
            "seo": {"tournament": {"name": "ATP Cup"}},
            "members": {"2": {"name": "Bob"}, "1": {"name": "Alice"}},
            "markets": {
                "m1": {
                    "model": "MTCH_R",
                    "selections": {
                        "s1": {"name": "Alice", "coeff": {"price": "2.0"}},
                        "s2": {"name": "Bob", "coeff": {"price": "3.0"}},
                    },
                }
            },
        }
    )
    assert json.loads(json.dumps(payload))["items"][0]["events"][0]["eventId"] == "E9"
    rows = MarathonAdapter(Settings()).parse_json(payload)
    assert rows[0].league == "ATP Cup"
    assert rows[0].participants == ("Alice", "Bob")
    assert rows[0].is_live is True
    assert rows[0].start_at == datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)
