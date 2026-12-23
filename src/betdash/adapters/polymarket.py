"""Read-only Polymarket prediction-market adapter (second market reference).

Fetches public Polymarket CLOB markets and converts two-way tennis winner
markets into canonical ``RawOdd`` quotes.  Read-only: no order placement, no
account, no private endpoints.  Token prices are 0-1 probabilities converted to
decimal odds (1 / price).  Markets without two valid token prices are skipped.

Run via the collector like any other adapter; health and rows are persisted to
the local SQLite DB and surfaced by the /adapters API endpoint.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import httpx

from betdash.db.repository import AdapterHealth
from betdash.normalize.models import RawOdd

logger = logging.getLogger(__name__)

ADAPTER_VERSION = "polymarket/1"
TIMEOUT_SECONDS = 10.0
_BASE_URL = "https://clob.polymarket.com/markets"
_PAGE_LIMIT = 1000
# Bounded pagination: a poll reads at most this many market pages.
_MAX_MARKET_PAGES = 5
_END_CURSOR = "LTE="

# Price must be strictly inside (0, 1) to produce finite decimal odds.
_PRICE_FLOOR = 1e-6
_PRICE_CAP = 1.0 - 1e-6

# Question contains one of these => treat as a tennis market.
_TENNIS_SIGNALS = (
    "tennis",
    "wimbledon",
    "roland garros",
    "french open",
    "us open",
    "australian open",
    "atp",
    "wta",
)

# Question boilerplate stripped from player names.
_QUESTION_PREFIXES = ("who will win ", "who wins ", "will ")


class PolymarketAdapter:
    """Fetch Polymarket pre-match tennis winner markets as a second market reference."""

    def __init__(
        self,
        settings: object,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self._client = client
        self._owns_client = client is None
        self._health = AdapterHealth(
            bookmaker="polymarket",
            status="degraded",
            last_success=None,
            error_count=0,
            adapter_version=ADAPTER_VERSION,
        )

    def _ensure_client(self) -> httpx.Client:
        if self._client is None:
            # Persistent client: reuse the TLS connection across 2-minute polls.
            self._client = httpx.Client(timeout=TIMEOUT_SECONDS)
            self._owns_client = True
        return self._client

    def _reset_owned_client(self) -> None:
        if not self._owns_client or self._client is None:
            return
        try:
            self._client.close()
        except Exception:
            logger.debug("polymarket: failed to close http client", exc_info=True)
        finally:
            self._client = None

    def fetch_snapshot(self) -> list[RawOdd]:
        """Return current Polymarket tennis winner quotes, or [] on failure."""

        client = self._ensure_client()
        try:
            markets = self._fetch_markets(client)
        except Exception as exc:
            logger.warning("polymarket: fetch_snapshot failed: %s", exc)
            logger.debug("polymarket: fetch_snapshot traceback", exc_info=True)
            self._mark_failure(str(exc) or type(exc).__name__)
            if isinstance(exc, httpx.TransportError):
                # A stalled/poisoned connection would fail every later poll.
                self._reset_owned_client()
            return []

        rows: list[RawOdd] = []
        for market in markets:
            try:
                parsed = self._parse_market(market)
            except Exception:
                logger.debug("polymarket: failed to parse market", exc_info=True)
                continue
            if parsed:
                rows.extend(parsed)

        # A valid payload with no tennis markets is a successful empty snapshot.
        self._mark_success()
        return rows

    @staticmethod
    def _fetch_markets(client: httpx.Client) -> list[dict]:
        """Read active markets across bounded cursor pages.

        The CLOB API returns at most ``_PAGE_LIMIT`` markets per page, so a
        single request would silently miss tennis markets further down the
        listing. Stops at the end cursor, a repeated cursor, or the page cap.
        """
        markets: list[dict] = []
        cursor: str | None = None
        seen: set[str] = set()
        for _ in range(_MAX_MARKET_PAGES):
            params: dict[str, str | int] = {
                "limit": _PAGE_LIMIT,
                "active": "true",
                "closed": "false",
            }
            if cursor:
                params["next_cursor"] = cursor
            response = client.get(_BASE_URL, params=params)
            response.raise_for_status()
            try:
                payload = response.json()
            except ValueError as exc:
                raise ValueError("polymarket response is not JSON") from exc
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, list):
                raise ValueError("unexpected_payload_shape")
            markets.extend(item for item in data if isinstance(item, dict))
            cursor = str(payload.get("next_cursor") or "")
            if not cursor or cursor == _END_CURSOR or cursor in seen:
                break
            seen.add(cursor)
        return markets

    def health(self) -> AdapterHealth:
        """Return the adapter's last known state."""

        return self._health

    @staticmethod
    def _is_tennis(question: str) -> bool:
        text = str(question or "").lower()
        return any(signal in text for signal in _TENNIS_SIGNALS)

    @staticmethod
    def _split_players(question: str) -> tuple[str, ...]:
        """Extract the two player names from a Polymarket question.

        Expected forms: "Tournament: Player1 vs. Player2", "Player1 vs Player2",
        or "Who will win Player1 vs. Player2?". Returns an empty tuple when the
        shape is ambiguous.
        """
        text = str(question or "")
        # Drop any leading tournament prefix after a colon.
        if ":" in text:
            text = text.split(":", 1)[1]
        for sep in (" vs. ", " vs ", " v "):
            if sep in text:
                parts = tuple(part.strip() for part in text.split(sep, 1) if part.strip())
                if len(parts) == 2 and all(parts):
                    return tuple(PolymarketAdapter._clean_player_name(part) for part in parts)
        return ()

    @staticmethod
    def _clean_player_name(name: str) -> str:
        """Strip question boilerplate ("Who will win", trailing "?") from a name."""
        text = name.strip().rstrip("?").strip()
        lowered = text.lower()
        for prefix in _QUESTION_PREFIXES:
            if lowered.startswith(prefix):
                return text[len(prefix) :].strip()
        return text

    @staticmethod
    def _match_price(player: str, price_by_outcome: dict[str, float]) -> float | None:
        """Resolve a player's price from token outcomes by case-insensitive match."""
        key = player.strip().lower()
        for outcome, price in price_by_outcome.items():
            if outcome.strip().lower() == key:
                return price
        # Substring fallback: "Djokovic" matches "Novak Djokovic".
        for outcome, price in price_by_outcome.items():
            out = outcome.strip().lower()
            if key in out or out in key:
                return price
        return None

    def _parse_market(self, market: object) -> list[RawOdd] | None:
        if not isinstance(market, dict):
            return None
        question = str(market.get("question") or "")
        if not self._is_tennis(question):
            return None
        tokens = market.get("tokens")
        if not isinstance(tokens, list) or len(tokens) < 2:
            return None
        players = self._split_players(question)
        if len(players) != 2:
            return None

        price_by_outcome: dict[str, float] = {}
        for token in tokens:
            if not isinstance(token, dict):
                continue
            outcome = token.get("outcome")
            price = token.get("price")
            if not outcome or price is None:
                continue
            try:
                price = float(price)
            except (TypeError, ValueError):
                continue
            if not (0.0 < price < 1.0):
                continue
            price_by_outcome[str(outcome).strip()] = price

        if len(price_by_outcome) < 2:
            return None

        p1_price = self._match_price(players[0], price_by_outcome)
        p2_price = self._match_price(players[1], price_by_outcome)
        if p1_price is None or p2_price is None:
            return None

        observed_at = datetime.now(timezone.utc)
        condition_id = str(market.get("condition_id") or "")
        rows: list[RawOdd] = []
        for outcome, price in (("p1", p1_price), ("p2", p2_price)):
            odds = 1.0 / min(max(price, _PRICE_FLOOR), _PRICE_CAP)
            rows.append(
                RawOdd(
                    bookmaker="polymarket",
                    source_event_id=condition_id,
                    sport="tennis",
                    league="",
                    participants=(players[0], players[1]),
                    market="match_winner",
                    outcome=outcome,
                    odds_decimal=round(odds, 4),
                    observed_at=observed_at,
                    is_live=False,
                    start_at=None,
                    line=None,
                )
            )
        return rows

    def _mark_success(self) -> None:
        self._health = AdapterHealth(
            bookmaker="polymarket",
            status="ok",
            last_success=datetime.now(timezone.utc),
            error_count=0,
            adapter_version=ADAPTER_VERSION,
        )

    def _mark_failure(self, reason: str | None = None) -> None:
        self._health = AdapterHealth(
            bookmaker="polymarket",
            status="degraded",
            last_success=self._health.last_success,
            error_count=self._health.error_count + 1,
            adapter_version=ADAPTER_VERSION,
            last_error=reason[:200] if reason else None,
        )
