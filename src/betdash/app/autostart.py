"""Install/remove user-session autostart for BetDash tray."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

APP_NAME = "betdash-tray"
DESKTOP_FILENAME = f"{APP_NAME}.desktop"


def autostart_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "autostart"


def desktop_path() -> Path:
    return autostart_dir() / DESKTOP_FILENAME


def _project_root() -> Path:
    # src/betdash/app/autostart.py -> repo root
    return Path(__file__).resolve().parents[3]


def _python_exec() -> str:
    return sys.executable


def _exec_command() -> str:
    root = _project_root()
    py = _python_exec()
    # Use python -m betdash.app --tray; set PYTHONPATH to src for dev checkouts.
    src = root / "src"
    # Quote paths for .desktop Exec (project path may contain spaces).
    return (
        f"/usr/bin/env PYSTRAY_BACKEND=appindicator PYTHONPATH=\"{src}\" "
        f"\"{py}\" -m betdash.app --tray"
    )


def render_desktop() -> str:
    root = _project_root()
    icon = root / "src" / "betdash" / "app" / "assets" / "betdash-tray.png"
    icon_line = f"Icon={icon}\n" if icon.exists() else "Icon=utilities-system-monitor\n"
    exec_cmd = _exec_command()
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.0\n"
        "Name=BetDash Tray\n"
        "Comment=Local BetDash dashboard/tray (collector + trainer)\n"
        f"Exec={exec_cmd}\n"
        f"Path={root}\n"
        f"{icon_line}"
        "Terminal=false\n"
        "Categories=Utility;Finance;\n"
        "StartupNotify=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )


def install_autostart() -> Path:
    path = desktop_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_desktop(), encoding="utf-8")
    return path


def remove_autostart() -> Path:
    path = desktop_path()
    if path.exists():
        path.unlink()
    return path


def autostart_status() -> dict[str, object]:
    path = desktop_path()
    return {
        "installed": path.exists(),
        "path": str(path),
        "exec": _exec_command(),
        "project_root": str(_project_root()),
    }


def start_tray_now() -> subprocess.Popen[str] | None:
    """Start tray in background for current session (best effort)."""
    root = _project_root()
    src = root / "src"
    env = os.environ.copy()
    env.setdefault("PYSTRAY_BACKEND", "appindicator")
    env["PYTHONPATH"] = str(src) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    cmd = [_python_exec(), "-m", "betdash.app", "--tray"]
    try:
        return subprocess.Popen(
            cmd,
            cwd=str(root),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
    except Exception:
        logger.warning("autostart: failed to start tray process", exc_info=True)
        return None
