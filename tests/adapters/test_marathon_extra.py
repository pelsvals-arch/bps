from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from betdash.adapters import marathon
from betdash.adapters.marathon import (
    MarathonAdapter,
    _balanced_json,
    _canon_sport,
    _collect_events,
    _extract_embedded_events,
    _extract_prices,
    _first_start,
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


def test_parse_fixture_skips_empty_event_ids_and_duplicate_prices() -> None:
    html = """
    <html><body>
      <div data-event-treeid="" data-sport="tennis">
        <span data-selection-price="2.0" data-selection-key="1"></span>
      </div>
      <div data-event-treeid="E1" data-sport="tennis">
        <span data-selection-price="2.0" data-selection-key="1"></span>
        <span data-selection-price="2.0" data-selection-key="1"></span>
        <span data-selection-price="bad" data-selection-key="1"></span>
        <span data-selection-price="3.0" data-selection-key="unknown">home</span>
      </div>
    </body></html>
    """
    rows = MarathonAdapter(Settings()).parse_fixture(html)
    assert [(r.source_event_id, r.outcome, r.odds_decimal) for r in rows] == [
        ("E1", "p1", 2.0),
        ("E1", "p1", 3.0),
    ]


def test_fetch_snapshot_keeps_an_internally_created_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sports/events"):
            return httpx.Response(200, json={"items": []})
        return httpx.Response(404)

    class _Client(httpx.Client):
        def close(self) -> None:
            closed.append(True)
            super().close()

    monkeypatch.setattr(
        marathon.httpx,
        "Client",
        lambda **kwargs: _Client(transport=httpx.MockTransport(handler), **kwargs),
    )

    adapter = MarathonAdapter(Settings())
    assert adapter.fetch_snapshot() == []
    assert adapter.health().status == "ok"
    # Persistent client: kept open for the next poll instead of closed per fetch.
    assert closed == []


def test_fetch_json_rejects_payloads_without_items() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"other": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        adapter = MarathonAdapter(Settings(), client=client)
        assert adapter._fetch_json(client, "https://marathon.test") is None
    finally:
        client.close()


def test_parse_json_skips_malformed_and_incomplete_entries() -> None:
    payload = {
        "items": [
            "bad-sport",
            {
                "name": "Tennis",
                "events": [
                    "bad-event",
                    {"eventId": ""},
                    {"eventId": "SKIP-SPORT", "sportCode": "football"},
                    {
                        "eventId": "E1",
                        "sportCode": "tennis",
                        "members": {"1": "bad", "2": {"name": ""}},
                        "markets": {
                            "m1": "bad-market",
                            "m2": {"model": "UNKNOWN", "selections": {}},
                            "m3": {
                                "model": "MTCH_R",
                                "selections": {
                                    "s1": "bad-selection",
                                    "s2": {"name": "nobody", "coeff": {"price": 2.0}},
                                    "s3": {"name": "1", "coeff": {"price": 1.0}},
                                },
                            },
                            "m4": {
                                "model": "MTCH_TTLG",
                                "selections": {
                                    "s1": {"name": "Больше (21.5)", "coeff": {"price": 1.9}},
                                    "s2": {"name": "Меньше (21.5)", "coeff": {"price": 1.9}},
                                    "s3": {"name": "Больше (23.5)", "coeff": {"price": 2.1}},
                                },
                            },
                        },
                    },
                    {
                        "eventId": "E1",
                        "sportCode": "tennis",
                        "markets": {
                            "m5": {
                                "model": "MTCH_R",
                                "selections": {
                                    "s1": {"name": "1", "coeff": {"price": 2.0}},
                                },
                            },
                        },
                    },
                ],
            },
        ]
    }

    rows = MarathonAdapter(Settings()).parse_json(payload)

    assert [(r.source_event_id, r.market, r.outcome, r.line) for r in rows] == [
        ("E1", "total_games", "over", 21.5),
        ("E1", "total_games", "under", 21.5),
        ("E1", "match_winner", "p1", None),
    ]


def test_parse_json_pairs_handicap_sides_by_line_magnitude() -> None:
    payload = {
        "items": [
            {
                "name": "Tennis",
                "events": [
                    {
                        "eventId": "E1",
                        "sportCode": "tennis",
                        "markets": {
                            "m1": {
                                "model": "MTCH_HB",
                                "selections": {
                                    "s1": {"name": "1 (+1.5)", "coeff": {"price": 1.9}},
                                    "s2": {"name": "2 (-1.5)", "coeff": {"price": 1.8}},
                                },
                            }
                        },
                    },
                    {
                        "eventId": "E2",
                        "sportCode": "tennis",
                        "markets": {
                            "m2": {
                                "model": "MTCH_HB",
                                "selections": {
                                    "s1": {"name": "2 (+1.5)", "coeff": {"price": 1.8}},
                                },
                            }
                        },
                    },
                ],
            }
        ]
    }

    rows = MarathonAdapter(Settings()).parse_json(payload)

    # Opposite signed lines are grouped by magnitude and stored p1-first;
    # a handicap market with a single side is dropped as incomplete.
    assert [(r.source_event_id, r.outcome, r.line) for r in rows] == [
        ("E1", "p1", 1.5),
        ("E1", "p2", 1.5),
    ]


def test_json_participants_handles_members_teams_and_names() -> None:
    assert _json_participants({"members": {"2": {"name": "B"}, "1": {"name": "A"}}}) == (
        "A",
        "B",
    )
    assert _json_participants({"members": {"x": {"name": "A"}}}) == ("A",)
    assert _json_participants({"members": {"1": "bad"}}) == ()
    assert _json_participants({"homeTeam": "A", "awayTeam": None}) == ()
    assert _json_participants({"homeTeam": {"members": "bad"}, "awayTeam": {"members": [1]}}) == ()
    assert _json_participants(
        {"homeTeam": {"members": [{"name": "A"}]}, "awayTeam": {"members": [{}]}}
    ) == ("A",)
    assert _json_participants({"name": "A - B"}) == ("A", "B")
    assert _json_participants({"name": "A"}) == ("A",)
    assert _json_participants({}) == ()


def test_json_league_prefers_tournament_then_header() -> None:
    assert _json_league({"seo": {"tournament": {"name": "ATP"}}}) == "ATP"
    assert _json_league({"seo": "bad", "header": "Tennis.ATP"}) == "ATP"
    assert _json_league({"header": "ATP"}) == "ATP"
    assert _json_league({}) == ""


def test_price_to_decimal_handles_raw_fractional_and_broken_prices() -> None:
    assert _price_to_decimal(2.5) == 2.5
    assert _price_to_decimal("bad") is None
    assert _price_to_decimal({"n": 1, "d": 2}) == 1.5
    assert _price_to_decimal({"n": 1}) is None
    assert _price_to_decimal({"n": "x", "d": 2}) is None
    assert _price_to_decimal({"n": 1, "d": 0}) is None
    assert _price_to_decimal({"n": 0, "d": 1}) is None


def test_selection_line_requires_market_and_number() -> None:
    assert _selection_line("match_winner", "A") is None
    assert _selection_line("total_games", "Больше (21,5)") == 21.5
    assert _selection_line("total_games", "Больше 21.5") == 21.5
    assert _selection_line("total_games", "Больше") is None


def test_json_outcome_match_winner_variants() -> None:
    assert _json_outcome("match_winner", "Ничья") == "draw"
    assert _json_outcome("match_winner", "draw") == "draw"
    assert _json_outcome("match_winner", "x") == "draw"
    assert _json_outcome("match_winner", "AB", ("A", "B")) is None
    assert _json_outcome("match_winner", "A", ("A", "B")) == "p1"
    assert _json_outcome("match_winner", "B", ("A", "B")) == "p2"
    assert _json_outcome("match_winner", "Победа 1") == "p1"
    assert _json_outcome("match_winner", "Победа 2") == "p2"
    assert _json_outcome("match_winner", "1 Something") == "p1"
    assert _json_outcome("match_winner", "Something П2") == "p2"
    assert _json_outcome("match_winner", "unknown") is None


def test_json_outcome_handicap_and_totals_variants() -> None:
    assert _json_outcome("game_handicap", "1 (-1.5)") == "p1"
    assert _json_outcome("game_handicap", "2 (-1.5)") == "p2"
    assert _json_outcome("game_handicap", "A (+1.5)", ("A", "B")) == "p1"
    assert _json_outcome("game_handicap", "B (+1.5)", ("A", "B")) == "p2"
    assert _json_outcome("game_handicap", "unknown") is None
    assert _json_outcome("total_games", "Больше") == "over"
    assert _json_outcome("total_games", "over 21.5") == "over"
    assert _json_outcome("total_games", "o 21.5") == "over"
    assert _json_outcome("total_games", "Меньше") == "under"
    assert _json_outcome("total_games", "under 21.5") == "under"
    assert _json_outcome("total_games", "u 21.5") == "under"
    assert _json_outcome("total_games", "21.5") is None
    assert _json_outcome("other", "x") is None


def test_parse_start_shapes_and_overflows() -> None:
    assert _parse_start(True) is None
    assert _parse_start(1.7e9) == datetime.fromtimestamp(1.7e9, timezone.utc)
    assert _parse_start(1.7e12) == datetime.fromtimestamp(1.7e9, timezone.utc)
    assert _parse_start(10**30) is None
    assert _parse_start(object()) is None
    assert _parse_start("  ") is None
    assert _parse_start("1700000000") == datetime.fromtimestamp(1700000000, timezone.utc)
    assert _parse_start("2026-01-01T00:00:00Z") is not None
    assert _parse_start("not-a-date") is None


def test_first_start_skips_invalid_values() -> None:
    assert _first_start({"start": "bad", "startTime": "1700000000"}) == datetime.fromtimestamp(
        1700000000, timezone.utc
    )
    assert _first_start({}) is None


def test_parse_odds_rejects_non_positive_and_invalid() -> None:
    assert _parse_odds("2,5") == 2.5
    assert _parse_odds("bad") is None
    assert _parse_odds(1.0) is None
    assert _parse_odds(float("nan")) is None


def test_blocked_detection_markers() -> None:
    assert marathon._looks_blocked("Please solve the CAPTCHA") is True
    assert marathon._looks_blocked("normal page") is False
    assert _is_unrecognized_or_blocked("<html><body>Access denied</body></html>") is True
    assert _is_unrecognized_or_blocked("<html><body>plain</body></html>") is True
    assert _is_unrecognized_or_blocked("<html><body data-event-treeid='1'></body></html>") is False


def test_embedded_event_extraction_variants() -> None:
    html = """
    <html><body>
      <script> </script>
      <script>window.__INIT_DATA__ = {broken};</script>
      <script>var initData = {"events": {"1": {"id": "1", "name": "A"}}};</script>
      <script>self.reactData = {"events": [{"eventId": "2", "name": "B"}]};</script>
    </body></html>
    """
    from lxml import html as lxml_html

    doc = lxml_html.fromstring(html)
    events = _extract_embedded_events(doc)
    assert set(events) == {"1", "2"}


def test_json_objects_from_script_fallback_paths() -> None:
    assert _json_objects_from_script("no data here") == []
    assert _json_objects_from_script("window.__INIT_DATA__ = {oops}") == []
    fallback = _json_objects_from_script('x = {"events": [1]}; y = {bad};')
    assert fallback == [{"events": [1]}]


def test_balanced_json_handles_escapes_and_unbalanced_text() -> None:
    assert _balanced_json('a = {"x": "}"}', 4) == '{"x": "}"}'
    assert _balanced_json('a = {"x": "\\\\"}', 4) == '{"x": "\\\\"}'
    assert _balanced_json('{"x": 1', 0) is None


def test_collect_events_walks_lists_and_maps() -> None:
    out: dict[str, dict] = {}
    _collect_events({"events": {"1": {"name": "A"}}}, out)
    _collect_events([{"id": "2", "name": "B"}], out, in_events=True)
    _collect_events([{"id": "3"}], out)
    _collect_events({"eventsMap": {"4": "bad"}}, out)
    assert set(out) == {"1", "2"}


def test_extract_prices_falls_back_to_event_node() -> None:
    from lxml import html as lxml_html

    doc = lxml_html.fromstring(
        "<div data-selection-price='2.5' data-selection-key='Match_Result.1'></div>"
    )
    assert _extract_prices(doc, "E1") == [("p1", 2.5)]


def test_outcome_from_key_and_text_variants() -> None:
    assert _outcome_from_key("", "E1") is None
    assert _outcome_from_key("E1@Match_Result.3", "E1") == "p2"
    assert _outcome_from_key("something_1", "E1") == "p1"
    assert _outcome_from_key("unknown", "E1") is None

    from lxml import html as lxml_html

    node = lxml_html.fromstring("<span>1</span>")
    assert _outcome_from_text(node) == "p1"
    node = lxml_html.fromstring("<span>3</span>")
    assert _outcome_from_text(node) == "p2"
    node = lxml_html.fromstring("<span>draw</span>")
    assert _outcome_from_text(node) is None


def test_participants_from_meta_lists_teams_and_name() -> None:
    from lxml import html as lxml_html

    node = lxml_html.fromstring("<div></div>")
    assert _participants({"participants": [{"name": "A"}, "B", ""]}, node) == ("A", "B")
    assert _participants({"participants": [{"name": ""}]}, node) == ()
    assert _participants({"team1": "A", "team2": "B"}, node) == ("A", "B")
    assert _participants({"name": "A vs B"}, node) == ("A", "B")
    assert _participants({"name": "A"}, node) == ("A",)
    assert _participants({}, node) == ()


def test_text_handles_none_strings_and_objects() -> None:
    assert _text(None) == ""
    assert _text(" A ") == "A"
    assert _text(5) == "5"


def test_canon_sport_aliases() -> None:
    assert _canon_sport("Теннис") == "tennis"
    assert _canon_sport("Table Tennis") == "tabletennis"
    assert _canon_sport(None) == ""


def test_parse_json_dedupes_repeated_selections() -> None:
    selection = {"name": "1", "coeff": {"price": 2.0}}
    payload = {
        "items": [
            {
                "name": "Tennis",
                "events": [
                    {
                        "eventId": "E1",
                        "sportCode": "tennis",
                        "markets": {
                            "m1": {"model": "MTCH_R", "selections": {"s1": dict(selection)}},
                            "m2": {"model": "MTCH_R", "selections": {"s2": dict(selection)}},
                        },
                    }
                ],
            }
        ]
    }

    rows = MarathonAdapter(Settings()).parse_json(payload)

    assert [(r.market, r.outcome) for r in rows] == [("match_winner", "p1")]


def test_json_objects_from_script_skips_unparseable_blobs() -> None:
    assert _json_objects_from_script('window.__INIT_DATA__ = {"events": ') == []
    assert _json_objects_from_script('prefix {"events": not-json}') == []


def test_is_unrecognized_or_blocked_treats_unparseable_html_as_blocked(monkeypatch) -> None:
    def boom(_text):
        raise ValueError("bad html")

    monkeypatch.setattr(marathon.lxml_html, "fromstring", boom)

    assert _is_unrecognized_or_blocked("<html>") is True


def test_json_outcome_prefers_longer_matching_participant() -> None:
    assert _json_outcome("match_winner", "Alexander vs Al", ("Al", "Alexander")) == "p2"
