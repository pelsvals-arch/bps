"""User systemd service management for 24/7 BetDash runtime."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SERVICE_NAME = "betdash.service"
WORKER_SERVICE_NAME = "betdash-worker.service"
MAINTENANCE_SERVICE_NAME = "betdash-maintenance.service"
MAINTENANCE_TIMER_NAME = "betdash-maintenance.timer"


def _project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _user_systemd_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "systemd" / "user"


def service_path() -> Path:
    return _user_systemd_dir() / SERVICE_NAME


def worker_service_path() -> Path:
    return _user_systemd_dir() / WORKER_SERVICE_NAME


def maintenance_service_path() -> Path:
    return _user_systemd_dir() / MAINTENANCE_SERVICE_NAME


def maintenance_timer_path() -> Path:
    return _user_systemd_dir() / MAINTENANCE_TIMER_NAME


def logs_dir() -> Path:
    return _project_root() / "data" / "logs"


def _python_exec() -> str:
    return sys.executable


def _db_path() -> str:
    return os.environ.get("DB_PATH", str(_project_root() / "data/betdash.sqlite"))


def render_unit() -> str:
    root = _project_root()
    src = root / "src"
    py = _python_exec()
    log_dir = logs_dir()
    db_path = _db_path()
    dashboard_page = root / "src/betdash/app/dashboard_page.py"
    # systemd: WorkingDirectory/StandardOutput append paths are not quoted;
    # ExecStart may quote arguments to handle spaces in project paths.
    return f"""[Unit]
Description=BetDash dashboard (background worker is separate)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={root}
Environment="PYTHONPATH={src}"
Environment="DB_PATH={db_path}"
Environment=PYTHONUNBUFFERED=1
Environment=DASHBOARD_WORKERS_ENABLED=0
ExecStart="{py}" -m streamlit run "{dashboard_page}" --server.headless true --server.address 127.0.0.1 --server.port 8501
Restart=always
RestartSec=10
StandardOutput=append:{log_dir / "betdash-service.log"}
StandardError=append:{log_dir / "betdash-service.err.log"}

[Install]
WantedBy=default.target
"""


def render_worker_unit() -> str:
    root = _project_root()
    src = root / "src"
    py = _python_exec()
    log_dir = logs_dir()
    db_path = _db_path()
    return f"""[Unit]
Description=BetDash background worker (collector + trainer)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={root}
Environment="PYTHONPATH={src}"
Environment="DB_PATH={db_path}"
Environment=PYTHONUNBUFFERED=1
MemoryHigh=3700M
MemoryMax=4G
MemorySwapMax=1G
ExecStart="{py}" -m betdash.app --worker
Restart=always
RestartSec=10
TimeoutStopSec=30
StandardOutput=append:{log_dir / "betdash-worker.log"}
StandardError=append:{log_dir / "betdash-worker.err.log"}

[Install]
WantedBy=default.target
"""


def render_maintenance_units() -> tuple[str, str]:
    root = _project_root()
    src = root / "src"
    py = _python_exec()
    log_dir = logs_dir()
    db_path = _db_path()
    service = f"""[Unit]
Description=betdash maintenance
After=network-online.target

[Service]
Type=oneshot
WorkingDirectory={root}
Environment="PYTHONPATH={src}"
Environment="DB_PATH={db_path}"
Environment=PYTHONUNBUFFERED=1
ExecStart="{py}" -m betdash.app --maintenance
Nice=10
MemoryHigh=8G
MemoryMax=12G
MemorySwapMax=4G
TimeoutStartSec=2h
TimeoutStopSec=120
StandardOutput=append:{log_dir / "betdash-maintenance.log"}
StandardError=append:{log_dir / "betdash-maintenance.err.log"}
"""
    timer = """[Unit]
Description=betdash maintenance timer

[Timer]
OnCalendar=*-*-* 04:30:00
Persistent=true
RandomizedDelaySec=600

[Install]
WantedBy=timers.target
"""
    return service, timer


def _systemctl(*args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    cmd = ["systemctl", "--user", *args]
    return subprocess.run(cmd, text=True, capture_output=True, check=check)


def install_service(enable_now: bool = True) -> dict[str, object]:
    if shutil.which("systemctl") is None:
        return {"ok": False, "error": "systemctl not found"}
    logs_dir().mkdir(parents=True, exist_ok=True)
    path = service_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_unit(), encoding="utf-8")
    daemon = _systemctl("daemon-reload")
    enable = _systemctl("enable", SERVICE_NAME) if enable_now else None
    start = _systemctl("restart", SERVICE_NAME) if enable_now else None
    return {
        "ok": daemon.returncode == 0
        and (enable is None or enable.returncode == 0)
        and (start is None or start.returncode == 0),
        "path": str(path),
        "daemon_reload": daemon.returncode,
        "enable": None if enable is None else enable.returncode,
        "start": None if start is None else start.returncode,
        "stderr": "\n".join(
            x
            for x in [
                (enable.stderr if enable else ""),
                (start.stderr if start else ""),
                daemon.stderr,
            ]
            if x
        ).strip(),
    }


def remove_service() -> dict[str, object]:
    if shutil.which("systemctl") is None:
        return {"ok": False, "error": "systemctl not found"}
    stop = _systemctl("disable", "--now", SERVICE_NAME)
    path = service_path()
    if path.exists():
        path.unlink()
    daemon = _systemctl("daemon-reload")
    return {
        "ok": daemon.returncode == 0,
        "path": str(path),
        "stop_disable": stop.returncode,
        "daemon_reload": daemon.returncode,
        "stderr": "\n".join(x for x in [stop.stderr, daemon.stderr] if x).strip(),
    }


def install_worker(enable_now: bool = True) -> dict[str, object]:
    if shutil.which("systemctl") is None:
        return {"ok": False, "error": "systemctl not found"}
    logs_dir().mkdir(parents=True, exist_ok=True)
    path = worker_service_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_worker_unit(), encoding="utf-8")
    maintenance_service, maintenance_timer = render_maintenance_units()
    maintenance_service_path().write_text(maintenance_service, encoding="utf-8")
    maintenance_timer_path().write_text(maintenance_timer, encoding="utf-8")
    daemon = _systemctl("daemon-reload")
    enable = _systemctl("enable", WORKER_SERVICE_NAME) if enable_now else None
    start = _systemctl("restart", WORKER_SERVICE_NAME) if enable_now else None
    timer = _systemctl("enable", "--now", MAINTENANCE_TIMER_NAME) if enable_now else None
    return {
        "ok": daemon.returncode == 0
        and (enable is None or enable.returncode == 0)
        and (start is None or start.returncode == 0)
        and (timer is None or timer.returncode == 0),
        "path": str(path),
        "maintenance_service": str(maintenance_service_path()),
        "maintenance_timer": str(maintenance_timer_path()),
        "daemon_reload": daemon.returncode,
        "enable": None if enable is None else enable.returncode,
        "start": None if start is None else start.returncode,
        "timer": None if timer is None else timer.returncode,
        "stderr": "\n".join(
            x
            for x in [
                (enable.stderr if enable else ""),
                (start.stderr if start else ""),
                (timer.stderr if timer else ""),
                daemon.stderr,
            ]
            if x
        ).strip(),
    }


def remove_worker() -> dict[str, object]:
    if shutil.which("systemctl") is None:
        return {"ok": False, "error": "systemctl not found"}
    stop = _systemctl("disable", "--now", WORKER_SERVICE_NAME)
    timer_stop = _systemctl("disable", "--now", MAINTENANCE_TIMER_NAME)
    path = worker_service_path()
    if path.exists():
        path.unlink()
    for extra in (maintenance_service_path(), maintenance_timer_path()):
        if extra.exists():
            extra.unlink()
    daemon = _systemctl("daemon-reload")
    return {
        "ok": daemon.returncode == 0,
        "path": str(path),
        "stop_disable": stop.returncode,
        "timer_disable": timer_stop.returncode,
        "daemon_reload": daemon.returncode,
        "stderr": "\n".join(
            x for x in [stop.stderr, timer_stop.stderr, daemon.stderr] if x
        ).strip(),
    }


def service_status() -> dict[str, object]:
    path = service_path()
    status = {
        "installed": path.exists(),
        "path": str(path),
        "logs_dir": str(logs_dir()),
    }
    if shutil.which("systemctl") is None:
        status["systemctl"] = False
        return status
    active = _systemctl("is-active", SERVICE_NAME)
    enabled = _systemctl("is-enabled", SERVICE_NAME)
    show = _systemctl(
        "show",
        SERVICE_NAME,
        "--property=ActiveState,SubState,UnitFileState,MainPID,ExecMainStatus,FragmentPath",
    )
    props: dict[str, str] = {}
    for line in show.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            props[k] = v
    status.update(
        {
            "systemctl": True,
            "active": active.stdout.strip(),
            "enabled": enabled.stdout.strip(),
            "props": props,
            "rc": {
                "active": active.returncode,
                "enabled": enabled.returncode,
                "show": show.returncode,
            },
        }
    )
    return status
