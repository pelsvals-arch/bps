import struct
import time
from dataclasses import replace
from types import SimpleNamespace

from betdash.adapters import winline
from betdash.db.repository import AdapterHealth


def _wire_string(value: str) -> bytes:
    encoded = value.encode("utf-8")
    return struct.pack("<H", len(encoded)) + encoded


def _frame() -> bytes:
    payload = struct.pack("<H", 1)
    payload += _wire_string("e1")
    payload += struct.pack("<B", 1)  # tennis
    payload += _wire_string("ATP") + _wire_string("A") + _wire_string("B")
    payload += struct.pack("<H", winline._MARKET_MATCH_WINNER)
    payload += struct.pack("<B", 1)  # outcome p1
    payload += struct.pack("<H", 200)  # odds 2.00
    payload += struct.pack("<B", 0)  # pre-match
    payload += struct.pack("<q", 0)
    return payload


class _FakeClient:
    def __init__(self, first_frame: bytes | None = None) -> None:
        self._frames = [first_frame] if first_frame is not None else []

    def send(self, message) -> None:
        return None

    def recv(self, timeout=10):
        if self._frames:
            return self._frames.pop(0)
        raise TimeoutError

    def close(self) -> None:
        return None


def _adapter() -> winline.WinlineAdapter:
    adapter = object.__new__(winline.WinlineAdapter)
    adapter.bookmaker = "winline"
    adapter.settings = SimpleNamespace(bookmaker_hosts={})
    adapter._health = AdapterHealth(
        bookmaker="winline",
        status="degraded",
        last_success=None,
        error_count=0,
        adapter_version=winline.ADAPTER_VERSION,
    )
    adapter.snapshot_generation = 0
    return adapter


def test_reconnect_delay_is_bounded():
    assert winline.reconnect_delay(0) == 1.0
    assert winline.reconnect_delay(3) == 4.0
    assert winline.reconnect_delay(20) == 60.0


def test_snapshot_generation_increments_only_on_success(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)
    adapter = _adapter()

    monkeypatch.setattr(winline, "_connect_ws", lambda *a, **k: _FakeClient(_frame()))
    rows = adapter.fetch_snapshot()
    assert len(rows) == 1
    assert rows[0].source_event_id == "e1"
    assert adapter.snapshot_generation == 1

    adapter._health = replace(adapter._health, error_count=20)

    def _fail(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(winline, "_connect_ws", _fail)
    assert adapter.fetch_snapshot() == []
    assert adapter.snapshot_generation == 1
    assert sleeps and sleeps[-1] == 5.0
