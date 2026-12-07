from __future__ import annotations

import gzip
import struct
from datetime import datetime, timezone
from pathlib import Path

import pytest

from betdash.adapters.winline import (
    ADAPTER_VERSION,
    INIT_MESSAGES,
    WS_PATH,
    WinlineAdapter,
    _ws_url,
)
from betdash.config import Settings
from betdash.db.repository import AdapterHealth

FIXTURES = Path(__file__).parent / "fixtures"
MENU_FRAME = (FIXTURES / "menu_tennis_491.bin.gz").read_bytes()
PREMATCH_FRAME = (FIXTURES / "prematch_tennis_17341085.bin.gz").read_bytes()

EVENT_ID = "17341085"
START_AT = datetime.fromtimestamp(1796659800, timezone.utc)


def _adapter() -> WinlineAdapter:
    return WinlineAdapter(Settings())


def _pack(*frames: bytes) -> bytes:
    """Wrap several complete messages in one STEP_PACK frame."""
    payload = struct.pack("<H", 20000)
    for frame in frames:
        message = gzip.decompress(frame)
        payload += struct.pack("<I", len(message)) + message
    return gzip.compress(payload)


def test_health_starts_degraded():
    adapter = _adapter()
    assert adapter.health() == AdapterHealth(
        bookmaker="winline",
        status="degraded",
        last_success=None,
        error_count=0,
        adapter_version=ADAPTER_VERSION,
    )


def test_handles_own_retry():
    assert getattr(WinlineAdapter, "handles_own_retry", False) is True


def test_init_messages_match_reverse_engineered_handshake():
    # The site bundle sends LOCALES.RU, which is base64 "AA==" (byte 0), not "ru".
    assert INIT_MESSAGES == ("lang", "AA==", "data", "WINLINE", "getdate")
    assert WS_PATH == "/data_ng?client=newsite&nb=true"


def test_menu_frame_only_updates_dictionaries():
    adapter = _adapter()
    assert adapter.parse_frame(MENU_FRAME) == []
    # The dictionary is now known, so the market decodes through the normal path.
    assert len(adapter.parse_frame(PREMATCH_FRAME)) == 2


def test_tennis_match_winner_extraction():
    adapter = _adapter()
    adapter.parse_frame(MENU_FRAME)
    rows = adapter.parse_frame(PREMATCH_FRAME)

    assert [r.outcome for r in rows] == ["p1", "p2"]
    assert [r.odds_decimal for r in rows] == [3.25, 1.29]
    row = rows[0]
    assert row.bookmaker == "winline"
    assert row.source_event_id == EVENT_ID
    assert row.sport == "tennis"
    assert row.league == "Копенгаген, Дания"
    assert row.participants == ("Бобишон М.", "Ринкон Д.")
    assert row.market == "match_winner"
    assert row.is_live is False
    assert row.start_at == START_AT
    assert row.observed_at.tzinfo is not None


def test_prematch_frame_without_menu_uses_match_winner_fallback():
    # Market 491 is decodable without the dictionary; other markets are not,
    # and the parser stops rather than desynchronising.
    rows = _adapter().parse_frame(PREMATCH_FRAME)
    assert [(r.outcome, r.odds_decimal) for r in rows] == [("p1", 3.25), ("p2", 1.29)]


def test_step_pack_is_unwrapped():
    rows = _adapter().parse_frame(_pack(MENU_FRAME, PREMATCH_FRAME))
    assert [r.odds_decimal for r in rows] == [3.25, 1.29]


@pytest.mark.parametrize(
    "frame",
    [
        b"",
        b"\x00",
        b"not-a-frame",
        b"\x1f\x8b\x08\x00garbage",
        gzip.compress(b"\x03\x00" + b"\x00" * 8),  # prematch header only
        PREMATCH_FRAME[: len(PREMATCH_FRAME) // 2],  # truncated gzip member
    ],
)
def test_malformed_frames_are_tolerated(frame):
    assert _adapter().parse_frame(frame) == []


def test_truncated_trailing_record_keeps_earlier_rows():
    body = gzip.decompress(PREMATCH_FRAME)
    line = body[-15:]  # the complete market-491 line record
    truncated = gzip.compress(body + line[:-3])
    rows = _adapter().parse_frame(truncated)
    assert [r.odds_decimal for r in rows] == [3.25, 1.29]


def test_ws_url_uses_configured_host():
    assert _ws_url("https://winline.ru") == "wss://wss.winline.ru" + WS_PATH
    assert _ws_url("https://winline.test") == "wss://winline.test" + WS_PATH


class _FakeConn:
    def __init__(self, frames: list[bytes]) -> None:
        self._frames = list(frames)
        self.sent: list[object] = []
        self.closed = False

    def send(self, message) -> None:
        self.sent.append(message)

    def recv(self, timeout=10):
        if self._frames:
            return self._frames.pop(0)
        raise TimeoutError

    def close(self) -> None:
        self.closed = True


def test_fetch_snapshot_success_marks_ok(monkeypatch):
    import betdash.adapters.winline as winline_mod

    conn = _FakeConn([MENU_FRAME, PREMATCH_FRAME])
    monkeypatch.setattr(winline_mod, "_connect_ws", lambda url, **kwargs: conn)

    adapter = _adapter()
    rows = adapter.fetch_snapshot()

    assert len(rows) == 2
    assert conn.sent == list(INIT_MESSAGES)
    assert conn.closed is True
    health = adapter.health()
    assert health.status == "ok"
    assert health.error_count == 0
    assert health.last_success is not None
    assert adapter.snapshot_generation == 1


def test_fetch_snapshot_no_market_data_marks_empty(monkeypatch):
    import betdash.adapters.winline as winline_mod

    conn = _FakeConn([MENU_FRAME])
    monkeypatch.setattr(winline_mod, "_connect_ws", lambda url, **kwargs: conn)

    adapter = _adapter()
    assert adapter.fetch_snapshot() == []
    health = adapter.health()
    assert health.status == "degraded"
    assert health.last_error == "empty_snapshot"
    # No-data is degraded visibility, but must not inflate failure counters.
    assert health.error_count == 0
    assert health.last_success is None
    assert adapter.snapshot_generation == 0


def test_fetch_snapshot_failure_marks_degraded(monkeypatch):
    import betdash.adapters.winline as winline_mod

    def boom(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(winline_mod, "_connect_ws", boom)
    monkeypatch.setattr(winline_mod.time, "sleep", lambda seconds: None)

    adapter = _adapter()
    assert adapter.fetch_snapshot() == []
    health = adapter.health()
    assert health.status == "degraded"
    assert health.error_count == 1
    assert health.last_success is None
