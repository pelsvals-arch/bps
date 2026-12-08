"""Edge cases for the Winline binary feed decoder and reconnect paths."""

from __future__ import annotations

import gzip
import struct
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

import betdash.adapters.winline as winline_mod
from betdash.adapters.winline import (
    WS_PATH,
    WinlineAdapter,
    _connect_ws,
    _parse_start_ts,
    _read_widgets,
    _split_messages,
    _Stream,
    _Truncated,
    _UnknownMarket,
    _ws_url,
)
from betdash.config import Settings

FIXTURES = Path(__file__).parent / "fixtures"
MENU_FRAME = (FIXTURES / "menu_tennis_491.bin.gz").read_bytes()
PREMATCH_FRAME = (FIXTURES / "prematch_tennis_17341085.bin.gz").read_bytes()
START_TS = 1796659800
NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)
HEADER = b"\x00" * 16


def _utf(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<H", len(raw)) + raw


def _event_body(event_id=1, championship=2, date=START_TS, members=("A", "B"), *, update=False):
    data = struct.pack("<III", event_id, event_id, event_id)
    data += b"\x00" * 4  # provider, category, idLive, linesAvailability
    data += b"\x00" * 2  # two unused bytes
    data += struct.pack("<H", 0)  # empty VWSDT widget block
    if update:
        data += struct.pack("<I", championship)
    data += struct.pack("<I", date)
    data += b"\x01\x00"  # count_add_line, isOD
    data += _utf(members[0]) + _utf(members[1])
    return data


def _championship_record(champ_id=2, sport_id=5):
    data = struct.pack("<iii", champ_id, sport_id, 1)
    data += _utf("ATP")
    data += struct.pack("<iii", 1, 2, 3)
    data += b"\x01"
    data += struct.pack("<ii", 4, 5)
    return b"\x02" + data


def _line_record(tip=491, odds=(325, 129)):
    data = struct.pack("<IHHH", 7, tip, 10000, 10000)
    data += b"".join(struct.pack("<H", value) for value in odds)
    return b"\x04" + data


def _update_line_record(tip=491, odds=(325, 129)):
    data = struct.pack("<IIHHH", 7, 1, tip, 10000, 10000)
    data += b"".join(struct.pack("<H", value) for value in odds)
    return bytes([43]) + data


def _pack_frames(*messages: bytes) -> bytes:
    """Wrap complete messages into one STEP_PACK frame."""

    payload = struct.pack("<H", 20000)
    for message in messages:
        payload += struct.pack("<I", len(message)) + message
    return gzip.compress(payload)


def _ready_adapter() -> WinlineAdapter:
    adapter = WinlineAdapter(Settings())
    adapter._events[1] = {
        "id": 1,
        "idChampionship": 2,
        "members": ("A", "B"),
        "date": START_TS,
    }
    adapter._championships[2] = {"id": 2, "idSport": 5, "name": "ATP"}
    return adapter


def _adapter() -> WinlineAdapter:
    return WinlineAdapter(Settings())


# --- _Stream ---------------------------------------------------------------


def test_stream_reads_signed_shorts_and_reports_truncation():
    stream = _Stream(struct.pack("<h", -1234))
    assert stream.i16() == -1234
    assert stream.remaining() == 0
    with pytest.raises(_Truncated):
        stream.i16()


# --- frame-level limits -----------------------------------------------------


def test_parse_frame_drops_oversized_payload(monkeypatch):
    monkeypatch.setattr(winline_mod, "_MAX_FRAME_BYTES", 8)
    assert _adapter().parse_frame(gzip.compress(b"\x03\x00" + HEADER)) == []


def test_parse_frame_stops_at_row_cap(monkeypatch):
    monkeypatch.setattr(winline_mod, "_MAX_ROWS", 1)
    first = (
        struct.pack("<H", 3)
        + HEADER
        + _championship_record()
        + b"\x03"
        + _event_body()
        + _line_record()
    )
    second = struct.pack("<H", 3) + HEADER + _line_record(odds=(400, 200))
    rows = _ready_adapter().parse_frame(_pack_frames(first, second))
    assert [r.odds_decimal for r in rows] == [3.25, 1.29]


# --- menu / prematch sub-steps ----------------------------------------------


def test_parse_menu_consumes_tv_and_variable_blocks():
    body = struct.pack("<I", 0)  # no sports
    body += struct.pack("<I", 0)  # no tip lines
    body += struct.pack("<I", 1) + struct.pack("<I", 7) + _utf("TV1")
    body += struct.pack("<I", 1) + b"\x05" + struct.pack("<I", 42)
    adapter = _adapter()
    adapter._parse_menu(_Stream(body))
    assert adapter._sports == {}
    assert adapter._tip_lines == {}


@pytest.mark.parametrize(
    "record",
    [
        # sub 1: country
        b"\x01"
        + struct.pack("<ii", 1, 2)
        + _utf("Russia")
        + struct.pack("<i", 3)
        + b"\x01"
        + struct.pack("<hh", 4, 5)
        + b"\x01",
        b"\x1f" + struct.pack("<II", 1, 2),  # sub 31: event time
        b"\x20" + struct.pack("<I", 1),  # sub 32: delete event
        b"\x21" + struct.pack("<I", 1) + b"\x00\x01",  # sub 33: event add
        b"\x2a" + struct.pack("<I", 1),  # sub 42: delete line
    ],
)
def test_parse_prematch_noop_substeps(record):
    rows: list = []
    _ready_adapter()._parse_prematch(_Stream(HEADER + record), rows, NOW)
    assert rows == []


def test_parse_prematch_reads_championship_event_and_update():
    adapter = _adapter()
    rows: list = []
    adapter._parse_prematch(_Stream(HEADER + _championship_record()), rows, NOW)
    assert adapter._championships[2]["name"] == "ATP"

    adapter._parse_prematch(
        _Stream(HEADER + _championship_record() + b"\x03" + _event_body()), rows, NOW
    )
    assert adapter._events[1]["members"] == ("A", "B")
    assert adapter._events[1]["idChampionship"] == 2

    adapter._parse_prematch(
        _Stream(HEADER + bytes([34]) + _event_body(championship=9, update=True)), rows, NOW
    )
    assert adapter._events[1]["idChampionship"] == 9


def test_parse_prematch_reads_line_update_and_rejects_unknown_substep():
    adapter = _ready_adapter()
    rows: list = []
    adapter._parse_prematch(_Stream(HEADER + _update_line_record()), rows, NOW)
    assert [r.odds_decimal for r in rows] == [3.25, 1.29]

    with pytest.raises(_Truncated):
        adapter._parse_prematch(_Stream(HEADER + b"\x63"), rows, NOW)


def test_parse_prematch_ignores_body_shorter_than_header():
    rows: list = []
    _ready_adapter()._parse_prematch(_Stream(b"\x03\x00\x00"), rows, NOW)
    assert rows == []


# --- market fields and line decoding ---------------------------------------


@pytest.mark.parametrize(
    "source,payload",
    [
        (3, b"\x01" + struct.pack("<H", 7)),
        (6, b"\x01" + struct.pack("<H", 7)),
        (4, struct.pack("<H", 7)),
        (7, struct.pack("<H", 7)),
        (51, b""),
        (151, b""),
        (61, b"\x01" + struct.pack("<H", 7)),
        (71, struct.pack("<H", 7)),
        (1, b""),
    ],
)
def test_read_market_fields_consumes_source_specific_bytes(source, payload):
    stream = _Stream(payload)
    WinlineAdapter._read_market_fields(stream, source)
    assert stream.remaining() == 0


@pytest.mark.parametrize(
    "source,extra_odds",
    [
        (1, ()),
        (2, (150,)),
        (5, (150,)),
        (51, (150,)),
        (9, (150, 160)),
    ],
)
def test_read_line_consumes_extra_odds_for_three_way_markets(source, extra_odds):
    adapter = _ready_adapter()
    adapter._tip_lines[491] = {"idTipEventSrc": source}
    payload = struct.pack("<IHHH", 7, 491, 10000, 10000)
    payload += b"".join(struct.pack("<H", value) for value in (325, 129, *extra_odds))
    stream = _Stream(payload)
    rows: list = []
    adapter._read_line(stream, 1, rows, NOW)
    assert stream.remaining() == 0
    assert [r.odds_decimal for r in rows] == [3.25, 1.29]


def test_read_update_line_consumes_market_fields_and_odds():
    adapter = _ready_adapter()
    adapter._tip_lines[491] = {"idTipEventSrc": 3}
    payload = struct.pack("<IIHHH", 7, 1, 491, 10000, 10000)
    payload += b"\x01" + struct.pack("<H", 5) + struct.pack("<HH", 325, 129)
    stream = _Stream(payload)
    rows: list = []
    adapter._read_update_line(stream, rows, NOW)
    assert stream.remaining() == 0
    assert [(r.outcome, r.odds_decimal) for r in rows] == [("p1", 3.25), ("p2", 1.29)]


@pytest.mark.parametrize(
    "source,extra_odds",
    [(2, (150,)), (5, (150,)), (51, (150,)), (9, (150, 160))],
)
def test_read_update_line_consumes_extra_odds(source, extra_odds):
    adapter = _ready_adapter()
    adapter._tip_lines[491] = {"idTipEventSrc": source}
    payload = struct.pack("<IIHHH", 7, 1, 491, 10000, 10000)
    payload += b"".join(struct.pack("<H", value) for value in (325, 129, *extra_odds))
    stream = _Stream(payload)
    rows: list = []
    adapter._read_update_line(stream, rows, NOW)
    assert stream.remaining() == 0
    assert [r.odds_decimal for r in rows] == [3.25, 1.29]


def test_market_source_rejects_unknown_tip_id():
    with pytest.raises(_UnknownMarket):
        _adapter()._market_source(9999)


def test_emit_skips_unknown_tips_events_and_non_tennis_championships():
    adapter = _ready_adapter()
    rows: list = []
    adapter._emit(rows, 1, 7, 999, [3.25, 1.29], NOW)
    adapter._emit(rows, 404, 7, 491, [3.25, 1.29], NOW)
    adapter._events[5] = {
        "id": 5,
        "idChampionship": 99,
        "members": ("A", "B"),
        "date": START_TS,
    }
    adapter._emit(rows, 5, 7, 491, [3.25, 1.29], NOW)
    assert rows == []
    adapter._championships[99] = {"id": 99, "idSport": 1, "name": "Football"}
    adapter._emit(rows, 5, 7, 491, [3.25, 1.29], NOW)
    assert rows == []


def test_emit_handles_short_odds_invalid_odds_and_empty_participant():
    adapter = _ready_adapter()
    rows: list = []
    adapter._emit(rows, 1, 7, 491, [3.25], NOW)
    assert [r.outcome for r in rows] == ["p1"]

    rows = []
    adapter._emit(rows, 1, 7, 491, [1.0, 0.5], NOW)
    assert rows == []

    adapter._events[1]["members"] = ("A", "")
    rows = []
    adapter._emit(rows, 1, 7, 491, [3.25, 1.29], NOW)
    assert len(rows) == 2
    assert all(r.participants == ("A",) for r in rows)


def test_remember_evicts_oldest_entry(monkeypatch):
    monkeypatch.setattr(winline_mod, "_MAX_RECORDS", 2)
    cache: dict = {}
    for key in (1, 2, 3):
        WinlineAdapter._remember(cache, key, {"id": key})
    assert list(cache) == [2, 3]


# --- connection / helper boundaries ----------------------------------------


def test_connect_ws_uses_websockets_sync_client(monkeypatch):
    calls: list = []
    fake_module = types.ModuleType("websockets.sync.client")

    def connect(url, **kwargs):
        calls.append((url, kwargs))
        return "connection"

    fake_module.connect = connect
    monkeypatch.setitem(sys.modules, "websockets.sync.client", fake_module)
    assert _connect_ws("wss://example.test", open_timeout=1) == "connection"
    assert calls == [("wss://example.test", {"open_timeout": 1})]


def test_ws_url_variants():
    assert _ws_url("https://winline.ru") == "wss://wss.winline.ru" + WS_PATH
    assert _ws_url("http://winline.ru") == "wss://wss.winline.ru" + WS_PATH
    assert _ws_url("http://winline.test/") == "ws://winline.test" + WS_PATH
    assert _ws_url("winline.test") == "wss://winline.test" + WS_PATH
    assert _ws_url("wss://winline.test" + WS_PATH) == "wss://winline.test" + WS_PATH


def test_split_messages_rejects_truncated_packed_message():
    payload = struct.pack("<H", 20000) + struct.pack("<I", 100) + b"\x03\x00"
    with pytest.raises(_Truncated):
        list(_split_messages(payload))


def test_read_widgets_handles_all_widget_types_and_truncated_block():
    payload = b"\x01\x04" + struct.pack("<HH", 1, 2)
    payload += b"\x02\x02" + b"\xaa\xbb"
    payload += b"\x03\x01" + b"\xcc"
    payload += b"\x04\x04" + b"\x01\x02\x03\x04"
    payload += b"\x09\x02" + b"\xdd\xee"
    stream = _Stream(struct.pack("<H", len(payload)) + payload)
    _read_widgets(stream)
    assert stream.remaining() == 0

    with pytest.raises(_Truncated):
        _read_widgets(_Stream(struct.pack("<H", 100) + b"\x09\x01\x00"))


def test_parse_start_ts_rejects_nonpositive_and_overflow_values():
    assert _parse_start_ts(0) is None
    assert _parse_start_ts(-1) is None
    assert _parse_start_ts(10**30) is None
    assert _parse_start_ts(START_TS) == datetime.fromtimestamp(START_TS, timezone.utc)


# --- fetch_snapshot resilience ----------------------------------------------


class _FakeConn:
    def __init__(self, frames=None, close_error: Exception | None = None) -> None:
        self.frames = list(frames or [])
        self.sent: list[str] = []
        self.closed = False
        self.close_error = close_error

    def send(self, message) -> None:
        self.sent.append(message)

    def recv(self, timeout=10):
        if self.frames:
            return self.frames.pop(0)
        raise TimeoutError

    def close(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


def test_fetch_snapshot_skips_non_binary_messages_and_duplicate_rows(monkeypatch):
    conn = _FakeConn(["text-message", PREMATCH_FRAME, PREMATCH_FRAME, b"ignored"])
    monkeypatch.setattr(winline_mod, "_connect_ws", lambda *a, **k: conn)
    rows = _adapter().fetch_snapshot()
    assert len(rows) == 2
    assert conn.closed is True


def test_fetch_snapshot_swallows_close_failures(monkeypatch):
    conn = _FakeConn([PREMATCH_FRAME], close_error=OSError("close failed"))
    monkeypatch.setattr(winline_mod, "_connect_ws", lambda *a, **k: conn)
    adapter = _adapter()
    assert len(adapter.fetch_snapshot()) == 2
    assert adapter.health().status == "ok"
    assert conn.closed is True


def test_fetch_snapshot_reconnects_once_after_failure(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(winline_mod.time, "sleep", sleeps.append)
    conn = _FakeConn([PREMATCH_FRAME])
    attempts: list[int] = []

    def connect(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("connection refused")
        return conn

    monkeypatch.setattr(winline_mod, "_connect_ws", connect)
    adapter = _adapter()
    assert len(adapter.fetch_snapshot()) == 2
    assert len(attempts) == 2
    assert len(sleeps) == 1
    assert adapter.health().status == "ok"
    assert adapter.health().error_count == 0
    assert adapter.snapshot_generation == 1
