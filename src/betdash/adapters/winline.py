"""Winline public binary WebSocket adapter.

Connects to Winline's public data feed without authentication, sends the
init sequence observed in the site bundle, and decodes the binary protocol
that the site uses (reverse-engineered from ``main.1e05e595f7079fed.js`` and
live traffic - see ``INTEGRATION.md``).

Wire format::

    binary WS frame := gzip member
    decompressed     := u16le step, body
    step 20000 (STEP_PACK): body := repeated { u32le length, message }
    step 16  (menu)      : dictionaries - sports, tip lines (markets), TVs
    step 3   (prematch)  : countries, championships, events, lines

``parse_frame`` is stateful across calls on purpose: the market dictionary
arrives in a step-16 frame before the step-3 line frame, and the number of
odds fields per line depends on it.  Feed every frame of a connection through
the same adapter instance, in order.
"""

from __future__ import annotations

import gzip
import logging
import math
import struct
import time
import zlib
from datetime import datetime, timezone

from betdash.config import Settings
from betdash.db.repository import AdapterHealth
from betdash.ingest.backoff import reconnect_delay
from betdash.normalize.models import RawOdd

logger = logging.getLogger(__name__)

ADAPTER_VERSION = "winline_ws/2"
WS_PATH = "/data_ng?client=newsite&nb=true"
# LOCALES.RU is "AA==" (base64 of byte 0x00) in the site bundle, not "ru".
INIT_MESSAGES = ("lang", "AA==", "data", "WINLINE", "getdate")

TENNIS_SPORT_ID = 5
_MARKET_MATCH_WINNER = 491  # step-16 tip line "Исход 12 (@NP@)"
_OUTCOMES = ("p1", "p2")

_STEP_PACK = 20000
_STEP_MENU = 16
_STEP_PREMATCH = 3

_PREMATCH_HEADER = 16
_LIVE_HEADER = 12

# Bounded caches: a long-lived adapter must not grow without limit.
_MAX_RECORDS = 50_000
_MAX_ROWS = 100_000
_MAX_FRAME_BYTES = 8 * 2**20

_SPORT_STRING_KEYS = ("NP", "RT", "FT", "HT", "P", "OT", "PEN", "Z", "W")

# Markets we can decode before the step-16 dictionary arrives.  Only the
# tennis match-winner market is needed for this adapter's goal.
_FALLBACK_MARKET_SRC = {_MARKET_MATCH_WINNER: 1}


class _Truncated(Exception):
    """The frame body ended in the middle of a record."""


class _UnknownMarket(Exception):
    """A line referenced a market id that is not in the dictionary."""


class _Stream:
    """Little-endian reader over one decompressed payload."""

    __slots__ = ("data", "pos")

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def remaining(self) -> int:
        return len(self.data) - self.pos

    def _need(self, count: int) -> None:
        if self.pos + count > len(self.data):
            raise _Truncated

    def u8(self) -> int:
        self._need(1)
        value = self.data[self.pos]
        self.pos += 1
        return value

    def u16(self) -> int:
        self._need(2)
        (value,) = struct.unpack_from("<H", self.data, self.pos)
        self.pos += 2
        return value

    def i16(self) -> int:
        self._need(2)
        (value,) = struct.unpack_from("<h", self.data, self.pos)
        self.pos += 2
        return value

    def u32(self) -> int:
        self._need(4)
        (value,) = struct.unpack_from("<I", self.data, self.pos)
        self.pos += 4
        return value

    def i32(self) -> int:
        self._need(4)
        (value,) = struct.unpack_from("<i", self.data, self.pos)
        self.pos += 4
        return value

    def raw(self, count: int) -> bytes:
        self._need(count)
        value = self.data[self.pos : self.pos + count]
        self.pos += count
        return value

    def utf(self) -> str:
        """u16 length-prefixed UTF-8 string (the JS client's ``readUTF``)."""
        return self.raw(self.u16()).decode("utf-8", "replace")


class WinlineAdapter:
    """Fetch and parse Winline's public binary pre-match feed."""

    handles_own_retry = True

    def __init__(self, settings: Settings) -> None:
        self.bookmaker = "winline"
        self.settings = settings
        self._health = AdapterHealth(
            bookmaker=self.bookmaker,
            status="degraded",
            last_success=None,
            error_count=0,
            adapter_version=ADAPTER_VERSION,
        )
        self.snapshot_generation = 0
        # Dictionaries / metadata carried between frames (bounded).
        self._sports: dict[int, dict] = {}
        self._tip_lines: dict[int, dict] = {}
        self._championships: dict[int, dict] = {}
        self._events: dict[int, dict] = {}

    # ------------------------------------------------------------------ API

    def parse_frame(self, data: bytes) -> list[RawOdd]:
        """Decode one binary Winline frame into canonical match-winner quotes.

        The frame may be a gzip member, may be a STEP_PACK that embeds several
        messages, and may be truncated or malformed: in every case the rows
        that could be decoded are returned and nothing is raised.  Dictionary
        and event state is kept on the instance, so call this for each frame
        of a connection in arrival order.
        """

        rows: list[RawOdd] = []
        observed_at = datetime.now(timezone.utc)
        try:
            payload = _maybe_decompress(data)
            if len(payload) < 2:
                return rows
            if len(payload) > _MAX_FRAME_BYTES:
                logger.warning("winline: dropping oversized frame (%d bytes)", len(payload))
                return rows
            for step, body in _split_messages(payload):
                self._handle_message(step, body, rows, observed_at)
                if len(rows) >= _MAX_ROWS:
                    logger.warning("winline: row cap reached, dropping rest of frame")
                    break
        except (
            _Truncated,
            _UnknownMarket,
            struct.error,
            IndexError,
            ValueError,
            UnicodeDecodeError,
            OSError,
        ):
            logger.debug("winline: partial/malformed frame, kept %d rows", len(rows), exc_info=True)
        return rows

    def fetch_snapshot(self) -> list[RawOdd]:
        """Connect to the public feed, read frames, and return parsed quotes.

        A single bounded retry reconnects from scratch: each fresh connection is
        an authoritative snapshot, so no delta replay is attempted. Failures
        degrade health and return an empty list rather than raising into the
        collector.
        """

        for attempt in range(2):
            client = None
            try:
                host = self.settings.bookmaker_hosts.get(self.bookmaker, "https://winline.ru")
                ws_url = _ws_url(host)
                client = _connect_ws(ws_url, open_timeout=10, close_timeout=5, max_size=2**20)
                for msg in INIT_MESSAGES:
                    client.send(msg)
                rows: list[RawOdd] = []
                seen: set[tuple[str, str, float, bool]] = set()
                received_data = False
                # Read a bounded number of frames; callers control polling cadence.
                for _ in range(32):
                    try:
                        message = client.recv(timeout=10)
                    except TimeoutError:
                        break
                    if not isinstance(message, (bytes, bytearray)):
                        continue
                    parsed = self.parse_frame(bytes(message))
                    if parsed:
                        received_data = True
                    for row in parsed:
                        key = (row.source_event_id, row.outcome, row.odds_decimal, row.is_live)
                        if key in seen:
                            continue
                        seen.add(key)
                        rows.append(row)
                if not received_data:
                    # A clean run with no market frames is a degraded snapshot,
                    # not a broken connection: retrying would only send the init
                    # sequence twice without adding information.
                    self._mark_empty()
                    return []
                self._mark_success()
                self.snapshot_generation += 1
                return rows
            except Exception:
                logger.warning("winline: fetch_snapshot failed", exc_info=True)
                delay = min(5.0, reconnect_delay(self._health.error_count))
                logger.info("winline: retry %d/1 in %.1fs", attempt + 1, delay)
                if attempt == 0:
                    time.sleep(delay)
                    continue
                # One failed poll counts once, even though it makes two attempts.
                self._mark_failure()
                return []
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        logger.debug("winline: failed to close ws client", exc_info=True)
        return []  # pragma: no cover - the second attempt always returns

    def health(self) -> AdapterHealth:
        return self._health

    # ------------------------------------------------------------- dispatch

    def _handle_message(
        self,
        step: int,
        body: _Stream,
        rows: list[RawOdd],
        observed_at: datetime,
    ) -> None:
        if step == _STEP_MENU:
            self._parse_menu(body)
        elif step == _STEP_PREMATCH:
            self._parse_prematch(body, rows, observed_at)
        # Live (step 4) and service messages are irrelevant for pre-match odds.

    # ---------------------------------------------------------------- menu

    def _parse_menu(self, body: _Stream) -> None:
        for _ in range(body.u32()):
            sport_id = body.i32()
            sort = body.i32()
            name = body.utf()
            strings = {key: body.utf() for key in _SPORT_STRING_KEYS}
            self._remember(
                self._sports,
                sport_id,
                {"id": sport_id, "sort": sort, "name": name, "strings": strings},
            )

        for _ in range(body.u32()):
            tip_id = body.u32()
            tip = {
                "id": tip_id,
                "sports": body.utf(),
                "favorite": body.u32(),
                "countV": body.u32(),
                "idTipEventSrc": body.u32(),
                "freeTextR": body.utf(),
            }
            tip["R"] = [body.utf() for _ in range(30)]
            self._remember(self._tip_lines, tip_id, tip)

        for _ in range(body.u32()):
            body.u32()  # TV id
            body.utf()  # TV name

        for _ in range(body.u32()):
            body.u8()  # variable key
            body.u32()  # variable value

    # ------------------------------------------------------------ prematch

    def _parse_prematch(
        self,
        body: _Stream,
        rows: list[RawOdd],
        observed_at: datetime,
    ) -> None:
        if len(body.data) < _PREMATCH_HEADER:
            return
        body.pos = _PREMATCH_HEADER
        current_championship = -1
        current_event = -1
        while body.remaining() > 0:
            sub = body.u8()
            if sub == 1:  # country
                body.i32()
                body.i32()
                body.utf()
                body.i32()
                body.u8()
                body.i16()
                body.i16()
                body.u8()
            elif sub == 2:  # championship
                championship = {
                    "id": body.i32(),
                    "idSport": body.i32(),
                    "idCountry": body.i32(),
                    "name": body.utf(),
                    "idSort": body.i32(),
                    "code": body.i32(),
                    "countSpecial": body.i32(),
                    "levelOnSite": body.u8(),
                    "idSortLevel": body.i32(),
                    "idSortNewLevel": body.i32(),
                }
                current_championship = championship["id"]
                self._remember(self._championships, championship["id"], championship)
            elif sub == 3:  # event
                event = self._read_event(body, current_championship, update=False)
                current_event = event["id"]
                self._remember(self._events, event["id"], event)
            elif sub == 4:  # line
                self._read_line(body, current_event, rows, observed_at)
            elif sub == 31:  # event time
                body.u32()
                body.u32()
            elif sub == 32:  # delete event
                body.u32()
            elif sub == 33:  # event add
                body.u32()
                body.u8()
                body.u8()
            elif sub == 34:  # event update
                event = self._read_event(body, current_championship, update=True)
                current_event = event["id"]
                self._remember(self._events, event["id"], event)
            elif sub == 42:  # delete line
                body.u32()
            elif sub == 43:  # line update
                self._read_update_line(body, rows, observed_at)
            else:
                raise _Truncated  # unknown sub-step: cannot stay in sync

    def _read_event(self, body: _Stream, current_championship: int, update: bool) -> dict:
        event: dict[str, object] = {
            "id": body.u32(),
            "idRadar": body.u32(),
            "idNative": body.u32(),
            "provider": body.u8(),
            "category": body.u8(),
            "idLive": body.u8(),
            "linesAvailability": body.u8(),
        }
        body.u8()  # unused by the site client
        body.u8()  # unused by the site client
        _read_widgets(body)
        event["idChampionship"] = body.u32() if update else current_championship
        event["date"] = body.u32()
        event["count_add_line"] = body.u8()
        event["isOD"] = body.u8()
        event["members"] = (body.utf(), body.utf())
        return event

    def _read_line(
        self, body: _Stream, event_id: int, rows: list[RawOdd], observed_at: datetime
    ) -> None:
        line_id = body.u32()
        tip_id = body.u16()
        body.u16()  # margin 1 (10000 == 1.0)
        body.u16()  # margin 2
        source = self._market_source(tip_id)
        self._read_market_fields(body, source)
        odds = [body.u16() / 100, body.u16() / 100]
        if source in (2, 5, 51):
            odds.append(body.u16() / 100)
        elif source == 9:
            odds.append(body.u16() / 100)
            odds.append(body.u16() / 100)
        self._emit(rows, event_id, line_id, tip_id, odds, observed_at)

    def _read_update_line(self, body: _Stream, rows: list[RawOdd], observed_at: datetime) -> None:
        line_id = body.u32()
        event_id = body.u32()
        tip_id = body.u16()
        body.u16()  # margin 1
        body.u16()  # margin 2
        source = self._market_source(tip_id)
        self._read_market_fields(body, source)
        odds = [body.u16() / 100, body.u16() / 100]
        if source in (2, 5, 51):
            odds.append(body.u16() / 100)
        elif source == 9:
            odds.append(body.u16() / 100)
            odds.append(body.u16() / 100)
        self._emit(rows, event_id, line_id, tip_id, odds, observed_at)

    def _market_source(self, tip_id: int) -> int:
        tip = self._tip_lines.get(tip_id)
        if tip is not None:
            return tip["idTipEventSrc"]
        if tip_id in _FALLBACK_MARKET_SRC:
            return _FALLBACK_MARKET_SRC[tip_id]
        raise _UnknownMarket(tip_id)

    @staticmethod
    def _read_market_fields(body: _Stream, source: int) -> None:
        """Market-dependent extra fields preceding the odds array."""
        if source in (3, 6):
            body.u8()
            body.u16()
        elif source in (4, 7):
            body.u16()
        elif source in (51, 151):
            pass
        elif source == 61:
            body.u8()
            body.u16()
        elif source == 71:
            body.u16()

    def _emit(
        self,
        rows: list[RawOdd],
        event_id: int,
        line_id: int,
        tip_id: int,
        odds: list[float],
        observed_at: datetime,
    ) -> None:
        if tip_id != _MARKET_MATCH_WINNER:
            return
        event = self._events.get(event_id)
        if event is None:
            return
        championship = self._championships.get(event["idChampionship"])
        if championship is None or championship["idSport"] != TENNIS_SPORT_ID:
            return
        participants = tuple(p for p in event["members"] if p)
        start_at = _parse_start_ts(event["date"])
        for index, outcome in enumerate(_OUTCOMES):
            if index >= len(odds):
                break
            value = odds[index]
            if not math.isfinite(value) or value <= 1:
                continue
            rows.append(
                RawOdd(
                    bookmaker=self.bookmaker,
                    source_event_id=str(event_id),
                    sport="tennis",
                    league=championship["name"],
                    participants=participants,
                    market="match_winner",
                    outcome=outcome,
                    odds_decimal=value,
                    observed_at=observed_at,
                    is_live=False,
                    start_at=start_at,
                )
            )

    @staticmethod
    def _remember(cache: dict, key, value) -> None:
        cache[key] = value
        if len(cache) > _MAX_RECORDS:
            cache.pop(next(iter(cache)))

    # ---------------------------------------------------------------- health

    def _mark_success(self) -> None:
        self._health = AdapterHealth(
            bookmaker=self.bookmaker,
            status="ok",
            last_success=datetime.now(timezone.utc),
            error_count=0,
            adapter_version=ADAPTER_VERSION,
        )

    def _mark_failure(self) -> None:
        self._health = AdapterHealth(
            bookmaker=self.bookmaker,
            status="degraded",
            last_success=self._health.last_success,
            error_count=self._health.error_count + 1,
            adapter_version=ADAPTER_VERSION,
        )

    def _mark_empty(self) -> None:
        self._health = AdapterHealth(
            bookmaker=self.bookmaker,
            status="degraded",
            last_success=self._health.last_success,
            error_count=self._health.error_count,
            adapter_version=ADAPTER_VERSION,
            last_error="empty_snapshot",
        )


# --------------------------------------------------------------- helpers


def _connect_ws(url: str, **kwargs):
    from websockets.sync.client import connect  # type: ignore[import-not-found]

    return connect(url, **kwargs)


def _ws_url(host: str) -> str:
    base = host.rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://") :]
    elif not base.startswith(("ws://", "wss://")):
        base = "wss://" + base
    # If caller passed a full wss host already including path, keep it.
    if base.endswith(WS_PATH):
        return base
    # default to wss.winline.ru for the configured winline host
    if base in {"wss://winline.ru", "ws://winline.ru"}:
        return "wss://wss.winline.ru" + WS_PATH
    return base + WS_PATH


def _maybe_decompress(data: bytes) -> bytes:
    # gzip magic header
    if len(data) >= 2 and data[0] == 0x1F and data[1] == 0x8B:
        try:
            return gzip.decompress(data)
        except (OSError, EOFError, zlib.error):
            return b""
    return data


def _split_messages(payload: bytes):
    """Yield (step, body) from one decompressed payload, unwrapping STEP_PACK."""
    step = struct.unpack_from("<H", payload, 0)[0]
    if step != _STEP_PACK:
        yield step, _Stream(payload[2:])
        return
    offset = 2
    while offset + 4 <= len(payload):
        (length,) = struct.unpack_from("<I", payload, offset)
        offset += 4
        end = offset + length
        if end > len(payload):
            raise _Truncated
        yield from _split_messages(payload[offset:end])
        offset = end


def _read_widgets(body: _Stream) -> None:
    """VWSDT TLV block attached to every event record."""
    block_len = body.u16()
    end = body.pos + block_len
    if end > len(body.data):
        raise _Truncated
    while body.pos < end:
        widget_type = body.u8()
        widget_len = body.u8()
        if widget_type == 1:
            sub_end = body.pos + widget_len
            while body.pos < sub_end:
                body.u16()
        elif widget_type == 2:
            body.u8()
            body.u8()
        elif widget_type == 3:
            body.u8()
        elif widget_type == 4:
            sub_end = body.pos + widget_len
            while body.pos < sub_end:
                body.u8()
                body.u8()
        else:
            body.raw(widget_len)


def _parse_start_ts(value: int) -> datetime | None:
    if value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
