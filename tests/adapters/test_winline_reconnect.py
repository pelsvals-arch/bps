import time
from dataclasses import replace
from pathlib import Path

from betdash.adapters import winline
from betdash.config import Settings

FIXTURES = Path(__file__).parent / "fixtures"
MENU_FRAME = (FIXTURES / "menu_tennis_491.bin.gz").read_bytes()
PREMATCH_FRAME = (FIXTURES / "prematch_tennis_17341085.bin.gz").read_bytes()
EVENT_ID = "17341085"


class _FakeClient:
    def __init__(self, frames: list[bytes] | None = None) -> None:
        self._frames = list(frames or [])

    def send(self, message) -> None:
        return None

    def recv(self, timeout=10):
        if self._frames:
            return self._frames.pop(0)
        raise TimeoutError

    def close(self) -> None:
        return None


def _adapter() -> winline.WinlineAdapter:
    return winline.WinlineAdapter(Settings())


def test_reconnect_delay_is_bounded():
    assert winline.reconnect_delay(0) == 1.0
    assert winline.reconnect_delay(3) == 4.0
    assert winline.reconnect_delay(20) == 60.0


def test_snapshot_generation_increments_only_on_success(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)
    adapter = _adapter()

    monkeypatch.setattr(
        winline, "_connect_ws", lambda *a, **k: _FakeClient([MENU_FRAME, PREMATCH_FRAME])
    )
    rows = adapter.fetch_snapshot()
    assert len(rows) == 2
    assert rows[0].source_event_id == EVENT_ID
    assert adapter.snapshot_generation == 1

    adapter._health = replace(adapter._health, error_count=20)

    def _fail(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(winline, "_connect_ws", _fail)
    assert adapter.fetch_snapshot() == []
    assert adapter.snapshot_generation == 1
    assert sleeps and sleeps[-1] == 5.0
