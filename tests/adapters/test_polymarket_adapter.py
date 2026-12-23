from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest

from betdash.adapters.polymarket import PolymarketAdapter
from betdash.config import Settings
from betdash.normalize.models import RawOdd


class _MockResponse:
    def __init__(self, payload: object, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        pass

    def json(self) -> object:
        return self._payload


def _market(question: str, tokens: list[dict], condition_id: str = "0xabc") -> dict:
    return {
        "question": question,
        "condition_id": condition_id,
        "active": True,
        "closed": False,
        "tokens": tokens,
    }


def _token(outcome: str, price: float) -> dict:
    return {"token_id": "0x1", "outcome": outcome, "price": price, "winner": False}


@pytest.fixture
def adapter() -> PolymarketAdapter:
    return PolymarketAdapter(Settings())


class TestIsTennis:
    def test_detects_tennis_question(self, adapter):
        assert PolymarketAdapter._is_tennis("2022 Wimbledon: Djokovic vs. Kyrgios")
        assert PolymarketAdapter._is_tennis("ATP: Alcaraz vs. Sinner")
        assert PolymarketAdapter._is_tennis("WTA: Swiatek vs. Gauff")

    def test_rejects_non_tennis(self, adapter):
        assert not PolymarketAdapter._is_tennis("NBA: Lakers vs. Bulls")
        assert not PolymarketAdapter._is_tennis("Will BTC hit $1m?")
        assert not PolymarketAdapter._is_tennis("")


class TestSplitPlayers:
    def test_splits_on_vs_dot(self, adapter):
        assert PolymarketAdapter._split_players("Wimbledon: Djokovic vs. Kyrgios") == (
            "Djokovic",
            "Kyrgios",
        )

    def test_splits_on_vs(self, adapter):
        assert PolymarketAdapter._split_players("Alcaraz vs Sinner") == ("Alcaraz", "Sinner")

    def test_strips_tournament_prefix(self, adapter):
        assert PolymarketAdapter._split_players(
            "2022 Wimbledon Championships: Djokovic vs. Kyrgios"
        ) == ("Djokovic", "Kyrgios")

    def test_returns_empty_for_ambiguous(self, adapter):
        assert PolymarketAdapter._split_players("Solo Player") == ()
        assert PolymarketAdapter._split_players("") == ()

    def test_strips_question_boilerplate(self, adapter):
        assert PolymarketAdapter._split_players("Who will win Djokovic vs. Kyrgios?") == (
            "Djokovic",
            "Kyrgios",
        )
        assert PolymarketAdapter._split_players("ATP: Who will win Alcaraz vs. Sinner?") == (
            "Alcaraz",
            "Sinner",
        )


class TestMatchPrice:
    def test_exact_match(self, adapter):
        prices = {"Djokovic": 0.81, "Kyrgios": 0.19}
        assert PolymarketAdapter._match_price("Djokovic", prices) == 0.81
        assert PolymarketAdapter._match_price("Kyrgios", prices) == 0.19

    def test_case_insensitive(self, adapter):
        prices = {"djokovic": 0.81}
        assert PolymarketAdapter._match_price("DJOKOVIC", prices) == 0.81

    def test_substring_fallback(self, adapter):
        prices = {"Novak Djokovic": 0.81}
        assert PolymarketAdapter._match_price("Djokovic", prices) == 0.81

    def test_returns_none_when_missing(self, adapter):
        assert PolymarketAdapter._match_price("Unknown", {"Djokovic": 0.81}) is None


class TestParseMarket:
    def test_parses_two_way_tennis_market(self, adapter):
        market = _market(
            "Wimbledon: Djokovic vs. Kyrgios",
            [_token("Djokovic", 0.81), _token("Kyrgios", 0.19)],
        )
        rows = PolymarketAdapter._parse_market(adapter, market)
        assert rows is not None
        assert len(rows) == 2
        for row in rows:
            assert isinstance(row, RawOdd)
            assert row.bookmaker == "polymarket"
            assert row.market == "match_winner"
            assert row.sport == "tennis"
            assert row.outcome in ("p1", "p2")
            assert row.odds_decimal > 1.0
            assert row.observed_at.tzinfo is not None
            assert row.is_live is False
        p1 = [r for r in rows if r.outcome == "p1"][0]
        p2 = [r for r in rows if r.outcome == "p2"][0]
        assert abs(p1.odds_decimal - (1.0 / 0.81)) < 0.001
        assert abs(p2.odds_decimal - (1.0 / 0.19)) < 0.001

    def test_skips_non_tennis(self, adapter):
        market = _market("NBA: Lakers vs. Bulls", [_token("Lakers", 0.5), _token("Bulls", 0.5)])
        assert PolymarketAdapter._parse_market(adapter, market) is None

    def test_skips_market_without_two_valid_prices(self, adapter):
        market = _market(
            "Wimbledon: Djokovic vs. Kyrgios", [_token("Djokovic", 0.0), _token("Kyrgios", 1.0)]
        )
        assert PolymarketAdapter._parse_market(adapter, market) is None

    def test_skips_market_with_single_outcome(self, adapter):
        market = _market("Wimbledon: Djokovic vs. Kyrgios", [_token("Djokovic", 0.81)])
        assert PolymarketAdapter._parse_market(adapter, market) is None

    def test_rounds_odds(self, adapter):
        market = _market(
            "Wimbledon: Djokovic vs. Kyrgios", [_token("Djokovic", 0.333), _token("Kyrgios", 0.667)]
        )
        rows = PolymarketAdapter._parse_market(adapter, market)
        assert rows is not None
        assert len(rows) == 2


class TestFetchSnapshot:
    def test_fetch_returns_rows_from_payload(self, adapter):
        payload = {
            "data": [
                _market(
                    "Wimbledon: Djokovic vs. Kyrgios",
                    [_token("Djokovic", 0.81), _token("Kyrgios", 0.19)],
                )
            ]
        }
        with patch.object(httpx.Client, "get") as mock_get:
            mock_get.return_value = _MockResponse(payload)
            rows = adapter.fetch_snapshot()
        assert len(rows) == 2
        assert adapter.health().status == "ok"

    def test_fetch_failure_marks_degraded(self, adapter):
        with patch.object(httpx.Client, "get") as mock_get:
            mock_get.side_effect = httpx.ConnectError("boom")
            rows = adapter.fetch_snapshot()
        assert rows == []
        assert adapter.health().status == "degraded"
        assert adapter.health().error_count == 1

    def test_fetch_empty_payload_returns_empty(self, adapter):
        with patch.object(httpx.Client, "get") as mock_get:
            mock_get.return_value = _MockResponse({"data": []})
            rows = adapter.fetch_snapshot()
        assert rows == []
        # A valid payload without tennis markets is success, not degradation.
        assert adapter.health().status == "ok"

    def test_fetch_follows_cursor_pages(self, adapter):
        market1 = _market(
            "Wimbledon: Djokovic vs. Kyrgios", [_token("Djokovic", 0.81), _token("Kyrgios", 0.19)]
        )
        market2 = _market(
            "ATP: Alcaraz vs. Sinner",
            [_token("Alcaraz", 0.6), _token("Sinner", 0.4)],
            condition_id="0xdef",
        )
        pages = [
            _MockResponse({"data": [market1], "next_cursor": "abc"}),
            _MockResponse({"data": [market2], "next_cursor": "LTE="}),
        ]
        with patch.object(httpx.Client, "get", side_effect=pages) as mock_get:
            rows = adapter.fetch_snapshot()
        assert len(rows) == 4
        assert mock_get.call_count == 2
        assert "next_cursor" not in mock_get.call_args_list[0].kwargs["params"]
        assert mock_get.call_args_list[1].kwargs["params"]["next_cursor"] == "abc"

    def test_fetch_stops_on_repeated_cursor(self, adapter, monkeypatch):
        monkeypatch.setattr("betdash.adapters.polymarket._MAX_MARKET_PAGES", 10)
        pages = [
            _MockResponse({"data": [], "next_cursor": "abc"}),
            _MockResponse({"data": [], "next_cursor": "abc"}),
        ]
        with patch.object(httpx.Client, "get", side_effect=pages) as mock_get:
            adapter.fetch_snapshot()
        assert mock_get.call_count == 2

    def test_fetch_respects_page_cap(self, adapter, monkeypatch):
        monkeypatch.setattr("betdash.adapters.polymarket._MAX_MARKET_PAGES", 2)
        pages = [
            _MockResponse({"data": [], "next_cursor": "a"}),
            _MockResponse({"data": [], "next_cursor": "b"}),
            _MockResponse({"data": [], "next_cursor": "c"}),
        ]
        with patch.object(httpx.Client, "get", side_effect=pages) as mock_get:
            adapter.fetch_snapshot()
        assert mock_get.call_count == 2

    def test_fetch_unexpected_shape_marks_degraded(self, adapter):
        with patch.object(httpx.Client, "get") as mock_get:
            mock_get.return_value = _MockResponse([1, 2])
            rows = adapter.fetch_snapshot()
        assert rows == []
        assert adapter.health().status == "degraded"
        assert adapter.health().last_error == "unexpected_payload_shape"

    def test_owned_client_reused_then_reset_after_failure(self, monkeypatch):
        real_client = httpx.Client
        clients: list[httpx.Client] = []
        state = {"fail": False}

        def factory(*args, **kwargs) -> httpx.Client:
            def handler(_: httpx.Request) -> httpx.Response:
                if state["fail"]:
                    raise httpx.ConnectError("offline")
                return httpx.Response(200, json={"data": []})

            client = real_client(transport=httpx.MockTransport(handler))
            clients.append(client)
            return client

        monkeypatch.setattr("betdash.adapters.polymarket.httpx.Client", factory)
        adapter = PolymarketAdapter(Settings())
        adapter.fetch_snapshot()
        adapter.fetch_snapshot()
        assert len(clients) == 1
        assert clients[0].is_closed is False

        state["fail"] = True
        adapter.fetch_snapshot()
        assert clients[0].is_closed is True

        state["fail"] = False
        adapter.fetch_snapshot()
        assert len(clients) == 2
        assert clients[1].is_closed is False
