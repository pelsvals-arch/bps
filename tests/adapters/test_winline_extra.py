from __future__ import annotations

import struct
from datetime import datetime, timezone

import pytest

from betdash.adapters import winline
from betdash.adapters.winline import (
    WS_PATH,
    WinlineAdapter,
    _connect_ws,
    _parse_start_ts,
    _read_widgets,
    _split_messages,
    _Stream,
    _ws_url,
)
from betdash.config import Settings
from betdash.normalize.models import RawOdd


def _u8(value: int) -> bytes:
    return struct.pack("<B", value)


def _u16(value: int) -> bytes:
    return struct.pack("<H", value)


def _i16(value: int) -> bytes:
    return struct.pack("<h", value)


def _u32(value: int) -> bytes:
    return struct.pack("<I", value)


def _i32(value: int) -> bytes:
    return struct.pack("<i", value)


def _utf(text: str) -> bytes:
    data = text.encode()
    return _u16(len(data)) + data


def _frame(step: int, body: bytes = b"") -> bytes:
    return _u16(step) + body


def _header() -> bytes:
    return _u32(0) * (winline._PREMATCH_HEADER // 4)


def _adapter() -> WinlineAdapter:
    return WinlineAdapter(Settings())


def _row() -> RawOdd:
    return RawOdd(
        bookmaker="winline",
        source_event_id="1",
        sport="tennis",
        league="ATP",
        participants=("A", "B"),
        market="match_winner",
        outcome="p1",
        odds_decimal=2.0,
        observed_at=datetime.now(timezone.utc),
        is_live=False,
    )


class _FakeWS:
    def __init__(self, messages: list[object], close_error: bool = False) -> None:
        self.messages = list(messages)
        self.sent: list[str] = []
        self.close_error = close_error

    def send(self, message: str) -> None:
        self.sent.append(message)

    def recv(self, timeout: int | None = None) -> object:
        if not self.messages:
            raise TimeoutError
        return self.messages.pop(0)

    def close(self) -> None:
        if self.close_error:
            raise RuntimeError("close failed")


def test_stream_i16_reads_signed_values() -> None:
    stream = _Stream(_i16(-2))
    assert stream.i16() == -2
    assert stream.remaining() == 0


def test_parse_frame_drops_oversized_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(winline, "_MAX_FRAME_BYTES", 4)
    assert _adapter().parse_frame(b"\x00" * 5) == []


def test_parse_frame_stops_at_row_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(winline, "_MAX_ROWS", 0)
    assert _adapter().parse_frame(_frame(999)) == []


def test_fetch_snapshot_skips_non_byte_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeWS(["not-bytes"])
    monkeypatch.setattr(winline, "_connect_ws", lambda url, **kwargs: client)
    adapter = _adapter()

    assert adapter.fetch_snapshot() == []
    assert adapter.health().last_error == "empty_snapshot"
    assert client.sent == list(winline.INIT_MESSAGES)


def test_fetch_snapshot_dedupes_repeated_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeWS([b"a", b"b"])
    monkeypatch.setattr(winline, "_connect_ws", lambda url, **kwargs: client)
    adapter = _adapter()
    row = _row()
    adapter.parse_frame = lambda data: [row]  # type: ignore[method-assign]

    assert adapter.fetch_snapshot() == [row]


def test_fetch_snapshot_ignores_close_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeWS([], close_error=True)
    monkeypatch.setattr(winline, "_connect_ws", lambda url, **kwargs: client)

    assert _adapter().fetch_snapshot() == []


def test_menu_frame_reads_tv_and_variables() -> None:
    body = _u32(0) + _u32(0) + _u32(1) + _u32(7) + _utf("TV") + _u32(1) + _u8(1) + _u32(9)
    assert _adapter().parse_frame(_frame(winline._STEP_MENU, body)) == []


def test_prematch_country_record_is_consumed() -> None:
    adapter = _adapter()
    payload = (
        _header()
        + _u8(1)
        + _i32(1)
        + _i32(2)
        + _utf("RU")
        + _i32(3)
        + _u8(0)
        + _i16(0)
        + _i16(0)
        + _u8(0)
    )

    adapter._parse_prematch(_Stream(payload), [], datetime.now(timezone.utc))


def test_prematch_misc_sub_steps_are_consumed() -> None:
    adapter = _adapter()
    payload = (
        _header()
        + _u8(31)
        + _u32(1)
        + _u32(2)
        + _u8(32)
        + _u32(3)
        + _u8(33)
        + _u32(4)
        + _u8(0)
        + _u8(0)
        + _u8(42)
        + _u32(5)
    )

    adapter._parse_prematch(_Stream(payload), [], datetime.now(timezone.utc))


def test_prematch_unknown_sub_step_raises_truncated() -> None:
    with pytest.raises(winline._Truncated):
        _adapter()._parse_prematch(_Stream(_header() + _u8(9)), [], datetime.now(timezone.utc))


def _event_bytes(event_id: int, *, update: bool, championship: int) -> bytes:
    return (
        _u32(event_id)
        + _u32(0)
        + _u32(0)
        + _u8(0)
        + _u8(0)
        + _u8(0)
        + _u8(0)
        + _u8(0)
        + _u8(0)
        + _u16(0)  # empty VWSDT widget block
        + (_u32(championship) if update else b"")
        + _u32(1_700_000_000)
        + _u8(0)
        + _u8(0)
        + _utf("A")
        + _utf("B")
    )


def test_prematch_event_update_sets_current_event() -> None:
    adapter = _adapter()
    payload = _header() + _u8(34) + _event_bytes(11, update=True, championship=3)

    adapter._parse_prematch(_Stream(payload), [], datetime.now(timezone.utc))

    assert adapter._events[11]["idChampionship"] == 3
    assert adapter._events[11]["members"] == ("A", "B")


def test_read_line_emits_for_three_way_and_four_way_sources() -> None:
    now = datetime.now(timezone.utc)
    adapter = _adapter()
    adapter._events[1] = {"id": 1, "idChampionship": 10, "members": ("A", "B"), "date": 0}
    adapter._championships[10] = {"id": 10, "idSport": winline.TENNIS_SPORT_ID, "name": "ATP"}

    rows: list[RawOdd] = []
    adapter._tip_lines[491] = {"id": 491, "idTipEventSrc": 2}
    body = _u32(50) + _u16(491) + _u16(0) + _u16(0) + _u16(200) + _u16(150) + _u16(300)
    adapter._read_line(_Stream(body), 1, rows, now)
    assert [row.odds_decimal for row in rows] == [2.0, 1.5]

    rows.clear()
    adapter._tip_lines[491] = {"id": 491, "idTipEventSrc": 9}
    body = _u32(51) + _u16(491) + _u16(0) + _u16(0) + _u16(200) + _u16(150) + _u16(300) + _u16(400)
    adapter._read_line(_Stream(body), 1, rows, now)
    assert [row.odds_decimal for row in rows] == [2.0, 1.5]


def test_read_update_line_emits() -> None:
    adapter = _adapter()
    adapter._events[1] = {"id": 1, "idChampionship": 10, "members": ("A", "B"), "date": 0}
    adapter._championships[10] = {"id": 10, "idSport": winline.TENNIS_SPORT_ID, "name": "ATP"}
    rows: list[RawOdd] = []
    body = _u32(50) + _u32(1) + _u16(491) + _u16(0) + _u16(0) + _u16(200) + _u16(150)

    adapter._read_update_line(_Stream(body), rows, datetime.now(timezone.utc))

    assert [row.odds_decimal for row in rows] == [2.0, 1.5]


def test_prematch_line_update_reads_extra_odds_fields() -> None:
    now = datetime.now(timezone.utc)
    for source, extra in ((2, _u16(300)), (9, _u16(300) + _u16(400))):
        adapter = _adapter()
        adapter._events[1] = {"id": 1, "idChampionship": 10, "members": ("A", "B"), "date": 0}
        adapter._championships[10] = {
            "id": 10,
            "idSport": winline.TENNIS_SPORT_ID,
            "name": "ATP",
        }
        adapter._tip_lines[491] = {"id": 491, "idTipEventSrc": source}
        payload = (
            _header()
            + _u8(43)
            + _u32(50)
            + _u32(1)
            + _u16(491)
            + _u16(0)
            + _u16(0)
            + _u16(200)
            + _u16(150)
            + extra
        )

        adapter._parse_prematch(_Stream(payload), [], now)


def test_market_source_unknown_raises() -> None:
    with pytest.raises(winline._UnknownMarket):
        _adapter()._market_source(999_999)


def test_read_market_fields_consumes_per_source() -> None:
    cases = {
        3: _u8(1) + _u16(2),
        6: _u8(1) + _u16(2),
        4: _u16(2),
        7: _u16(2),
        51: b"",
        61: _u8(1) + _u16(2),
        71: _u16(2),
    }
    for source, payload in cases.items():
        stream = _Stream(payload)
        WinlineAdapter._read_market_fields(stream, source)
        assert stream.remaining() == 0, source


def test_emit_skips_unusable_records() -> None:
    adapter = _adapter()
    rows: list[RawOdd] = []
    now = datetime.now(timezone.utc)

    adapter._emit(rows, 1, 2, 999, [2.0], now)
    adapter._emit(rows, 1, 2, 491, [2.0], now)
    adapter._events[1] = {"id": 1, "idChampionship": 10, "members": ("A", "B"), "date": 0}
    adapter._emit(rows, 1, 2, 491, [2.0], now)
    adapter._championships[10] = {"id": 10, "idSport": 7, "name": "Football"}
    adapter._emit(rows, 1, 2, 491, [2.0], now)
    adapter._championships[10] = {"id": 10, "idSport": winline.TENNIS_SPORT_ID, "name": "ATP"}
    adapter._emit(rows, 1, 2, 491, [], now)
    adapter._emit(rows, 1, 2, 491, [float("nan"), 0.5], now)

    assert rows == []


def test_remember_evicts_oldest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(winline, "_MAX_RECORDS", 1)
    cache: dict[str, int] = {}
    WinlineAdapter._remember(cache, "a", 1)
    WinlineAdapter._remember(cache, "b", 2)
    assert cache == {"b": 2}


def test_ws_url_variants() -> None:
    assert _ws_url("http://127.0.0.1:8000") == "ws://127.0.0.1:8000" + WS_PATH
    assert _ws_url("127.0.0.1:8000") == "wss://127.0.0.1:8000" + WS_PATH
    assert _ws_url("wss://example.test" + WS_PATH) == "wss://example.test" + WS_PATH


def test_split_messages_raises_on_truncated_pack() -> None:
    with pytest.raises(winline._Truncated):
        list(_split_messages(struct.pack("<HI", winline._STEP_PACK, 99)))


def test_read_widgets_handles_every_widget_type() -> None:
    widgets = (
        _u8(1)
        + _u8(4)
        + _u16(1)
        + _u16(2)
        + _u8(2)
        + _u8(2)
        + _u8(0)
        + _u8(0)
        + _u8(3)
        + _u8(1)
        + _u8(0)
        + _u8(4)
        + _u8(4)
        + _u8(0)
        + _u8(0)
        + _u8(0)
        + _u8(0)
        + _u8(9)
        + _u8(2)
        + b"ab"
    )
    stream = _Stream(_u16(len(widgets)) + widgets)

    _read_widgets(stream)

    assert stream.remaining() == 0


def test_read_widgets_truncated_block_raises() -> None:
    with pytest.raises(winline._Truncated):
        _read_widgets(_Stream(_u16(5) + b"\x00"))


def test_parse_start_ts_bounds() -> None:
    assert _parse_start_ts(0) is None
    assert _parse_start_ts(10**30) is None
    assert _parse_start_ts(1_700_000_000).year == 2023


def test_connect_ws_delegates(monkeypatch: pytest.MonkeyPatch) -> None:
    import websockets.sync.client as ws_client

    monkeypatch.setattr(ws_client, "connect", lambda url, **kwargs: (url, kwargs))

    assert _connect_ws("wss://x", open_timeout=1) == ("wss://x", {"open_timeout": 1})
