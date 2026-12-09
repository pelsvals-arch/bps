from __future__ import annotations

import json
import os
import sys
import threading
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from betdash.app.tray import TrayController, _load_pystray
from betdash.config import Settings


class _FakeImage:
    def __init__(self, size: tuple[int, int] = (64, 64)) -> None:
        self.size = size

    def convert(self, mode: str) -> _FakeImage:
        return self

    def resize(self, size: tuple[int, int]) -> _FakeImage:
        self.size = size
        return self


class _FakeDraw:
    calls: list[tuple[str, tuple, dict]] = []

    def __init__(self, image: object) -> None:
        self.image = image

    def rectangle(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("rectangle", args, kwargs))

    def text(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("text", args, kwargs))

    def ellipse(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("ellipse", args, kwargs))


def _install_fake_pil(monkeypatch: pytest.MonkeyPatch, *, open_error: bool = False) -> None:
    image_mod = types.ModuleType("PIL.Image")
    image_mod.new = lambda mode, size, color=None: _FakeImage(tuple(size))  # type: ignore[attr-defined]
    if open_error:
        image_mod.open = lambda path: (_ for _ in ()).throw(RuntimeError("bad asset"))  # type: ignore[attr-defined]
    else:
        image_mod.open = lambda path: _FakeImage()  # type: ignore[attr-defined]
    image_mod.alpha_composite = lambda a, b: a  # type: ignore[attr-defined]
    draw_mod = types.ModuleType("PIL.ImageDraw")
    draw_mod.Draw = lambda image: _FakeDraw(image)  # type: ignore[attr-defined]
    pil = types.ModuleType("PIL")
    pil.Image = image_mod  # type: ignore[attr-defined]
    pil.ImageDraw = draw_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "PIL", pil)
    monkeypatch.setitem(sys.modules, "PIL.Image", image_mod)
    monkeypatch.setitem(sys.modules, "PIL.ImageDraw", draw_mod)


def _install_fake_pystray(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    class _Menu:
        def __init__(self, *items: object) -> None:
            self.items = items

    class _MenuItem:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.args = args
            self.kwargs = kwargs

    class _Icon:
        def __init__(self, name: str, image: object, title: str, menu: object) -> None:
            self.name = name
            self.image = image
            self.title = title
            self.menu = menu
            self.icon = None
            self.ran: str | None = None
            self.stopped = False

        def run_detached(self) -> None:
            self.ran = "detached"

        def run(self) -> None:
            self.ran = "blocking"

        def stop(self) -> None:
            self.stopped = True

        def notify(self, *args: object) -> None:
            self.notified = args

    fake = types.ModuleType("pystray")
    fake.Menu = _Menu  # type: ignore[attr-defined]
    fake.MenuItem = _MenuItem  # type: ignore[attr-defined]
    fake.Icon = _Icon  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pystray", fake)
    return fake


def test_load_pystray_sets_backend_and_returns_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYSTRAY_BACKEND", raising=False)
    fake = _install_fake_pystray(monkeypatch)
    _install_fake_pil(monkeypatch)

    pystray, image, image_draw = _load_pystray()

    assert pystray is fake
    assert image is sys.modules["PIL.Image"]
    assert image_draw is sys.modules["PIL.ImageDraw"]
    assert os.environ["PYSTRAY_BACKEND"] == "appindicator"


def test_start_dashboard_when_already_running_only_refreshes() -> None:
    controller = TrayController()
    controller._dashboard_process = SimpleNamespace(poll=lambda: None)  # type: ignore[assignment]
    refreshed: list[int] = []
    controller._refresh_icon_locked = lambda: refreshed.append(1)  # type: ignore[method-assign]

    controller.start_dashboard()

    assert refreshed == [1]


def test_start_dashboard_failure_clears_process(monkeypatch: pytest.MonkeyPatch) -> None:
    controller = TrayController()
    refreshed: list[int] = []
    controller._refresh_icon_locked = lambda: refreshed.append(1)  # type: ignore[method-assign]

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("no streamlit")

    monkeypatch.setattr("betdash.app.tray.subprocess.Popen", boom)

    controller.start_dashboard()

    assert controller._dashboard_process is None
    assert refreshed == [1]


def test_stop_dashboard_kills_when_terminate_fails() -> None:
    class _Proc:
        def __init__(self) -> None:
            self.killed = False

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            raise RuntimeError("cannot terminate")

        def wait(self, timeout: float | None = None) -> None:
            raise RuntimeError("cannot wait")

        def kill(self) -> None:
            self.killed = True

    proc = _Proc()
    controller = TrayController()
    controller._dashboard_process = proc  # type: ignore[assignment]
    controller._refresh_icon_locked = lambda: None  # type: ignore[method-assign]

    controller.stop_dashboard()

    assert proc.killed is True


def test_stop_dashboard_survives_kill_failure() -> None:
    class _Proc:
        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            raise RuntimeError("cannot terminate")

        def wait(self, timeout: float | None = None) -> None:
            raise RuntimeError("cannot wait")

        def kill(self) -> None:
            raise RuntimeError("cannot kill")

    controller = TrayController()
    controller._dashboard_process = _Proc()  # type: ignore[assignment]
    controller._refresh_icon_locked = lambda: None  # type: ignore[method-assign]

    controller.stop_dashboard()


def test_status_reads_health_and_swallows_repository_errors() -> None:
    controller = TrayController()
    row = SimpleNamespace(
        bookmaker="pari",
        status="ok",
        last_success=None,
        error_count=0,
        adapter_version="json_family/1",
    )
    controller._repo = lambda: SimpleNamespace(list_adapter_health=lambda: [row])  # type: ignore[method-assign]
    controller._read_training_status = lambda: {"started": False, "last_run_id": None}  # type: ignore[method-assign]

    status = controller.status()

    assert status["adapters"] == [
        {
            "bookmaker": "pari",
            "status": "ok",
            "last_success": None,
            "error_count": 0,
            "adapter_version": "json_family/1",
        }
    ]

    def broken() -> object:
        raise RuntimeError("db gone")

    controller._repo = broken  # type: ignore[method-assign]
    fallback = controller.status()
    assert fallback["adapters"] == []
    assert fallback["training"] == {"started": False, "last_run_id": None}


def test_read_training_status_missing_invalid_and_valid(tmp_path: Path) -> None:
    controller = TrayController(settings=Settings(checkpoint_dir=str(tmp_path)))
    assert controller._read_training_status() == {"started": False, "last_run_id": None}

    checkpoint = tmp_path / "trainer_checkpoint.json"
    checkpoint.write_text("{not json", encoding="utf-8")
    assert controller._read_training_status() == {"started": False, "last_run_id": None}

    checkpoint.write_text(
        json.dumps({"last_run_id": "R1", "features_version": "v2", "processed_count": 7}),
        encoding="utf-8",
    )
    assert controller._read_training_status() == {
        "started": False,
        "last_run_id": "R1",
        "features_version": "v2",
        "processed_count": 7,
    }


def test_build_icon_falls_back_to_drawn_image(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_fake_pil(monkeypatch)
    controller = TrayController()
    monkeypatch.setattr(Path, "exists", lambda self: False)
    _FakeDraw.calls.clear()

    image = controller._build_icon_image(running=True)

    assert isinstance(image, _FakeImage)
    kinds = [call[0] for call in _FakeDraw.calls]
    assert kinds == ["rectangle", "text", "rectangle"]


def test_build_icon_falls_back_when_asset_is_broken(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_pil(monkeypatch, open_error=True)
    controller = TrayController()
    monkeypatch.setattr(Path, "exists", lambda self: True)

    image = controller._build_icon_image(running=False)

    assert isinstance(image, _FakeImage)


def test_build_icon_reads_running_state_when_not_given(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_pil(monkeypatch)
    controller = TrayController()
    monkeypatch.setattr(Path, "exists", lambda self: False)
    monkeypatch.setattr(controller, "dashboard_running", lambda: True)
    _FakeDraw.calls.clear()

    image = controller._build_icon_image()

    assert isinstance(image, _FakeImage)
    kinds = [call[0] for call in _FakeDraw.calls]
    assert kinds == ["rectangle", "text", "rectangle"]


def test_refresh_icon_swallows_build_errors() -> None:
    class _Icon:
        icon = None
        title = None

    controller = TrayController()
    controller._icon = _Icon()  # type: ignore[assignment]
    controller._build_icon_image = lambda running: (_ for _ in ()).throw(RuntimeError("x"))  # type: ignore[method-assign]

    controller.refresh_icon()


def test_monitor_loop_refreshes_until_stopped() -> None:
    controller = TrayController()
    controller.status_poll_seconds = 0.0
    controller._stop_event = threading.Event()

    def refresh() -> None:
        controller._stop_event.set()
        raise RuntimeError("refresh failed")

    controller.refresh_icon = refresh  # type: ignore[method-assign]

    controller._monitor_loop()


def test_start_and_run_build_menu_and_icon(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_pystray(monkeypatch)
    _install_fake_pil(monkeypatch)
    controller = TrayController()
    controller._build_icon_image = lambda running=None: "img"  # type: ignore[method-assign]
    controller._icon_title = lambda: "title"  # type: ignore[method-assign]
    controller._monitor_loop = lambda: None  # type: ignore[method-assign]

    controller.start(detached=True)

    icon = controller._icon
    assert icon.name == "betdash"
    assert icon.image == "img"
    assert icon.title == "title"
    assert icon.ran == "detached"

    controller.run()
    assert controller._icon is not icon


def test_start_autostarts_dashboard(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_pystray(monkeypatch)
    _install_fake_pil(monkeypatch)
    controller = TrayController(autostart_dashboard=True)
    controller._build_icon_image = lambda running=None: "img"  # type: ignore[method-assign]
    controller._icon_title = lambda: "title"  # type: ignore[method-assign]
    controller._monitor_loop = lambda: None  # type: ignore[method-assign]
    started: list[int] = []
    controller.start_dashboard = lambda: started.append(1)  # type: ignore[method-assign]

    controller.start(detached=True)

    assert started == [1]


def test_emit_status_calls_callback_and_notifies() -> None:
    notified: list[tuple] = []

    class _Icon:
        def notify(self, *args: object) -> None:
            notified.append(args)

    controller = TrayController()
    controller._icon = _Icon()  # type: ignore[assignment]
    controller._on_status = lambda text: None
    controller.refresh_icon = lambda: None  # type: ignore[method-assign]
    controller.status = lambda: {  # type: ignore[method-assign]
        "dashboard_running": True,
        "adapters": [{"status": "ok"}],
        "training": {"last_run_id": "R1"},
    }

    text = controller._emit_status()

    assert "RUNNING" in text
    assert notified and notified[0][1] == "BetDash status"


def test_emit_status_swallows_notify_errors() -> None:
    class _Icon:
        def notify(self, *args: object) -> None:
            raise RuntimeError("no notifications")

    controller = TrayController()
    controller._icon = _Icon()  # type: ignore[assignment]
    controller.refresh_icon = lambda: None  # type: ignore[method-assign]
    controller.status = lambda: {"dashboard_running": False, "adapters": [], "training": {}}  # type: ignore[method-assign]

    assert "STOPPED" in controller._emit_status()


def test_stop_stops_icon_and_joins_monitor() -> None:
    class _Icon:
        def stop(self) -> None:
            raise RuntimeError("cannot stop")

    class _Monitor:
        def __init__(self) -> None:
            self.joined: float | None = None

        def is_alive(self) -> bool:
            return True

        def join(self, timeout: float | None = None) -> None:
            self.joined = timeout

    controller = TrayController()
    controller._icon = _Icon()  # type: ignore[assignment]
    controller.stop_dashboard = lambda: None  # type: ignore[method-assign]
    monitor = _Monitor()
    controller._monitor_thread = monitor  # type: ignore[assignment]

    controller.stop()

    assert controller._icon is None
    assert controller._monitor_thread is None
    assert monitor.joined == 1
    assert controller._stop_event.is_set()
