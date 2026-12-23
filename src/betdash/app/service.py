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
    # systemd path settings consume the rest of the line, so quoting would make
    # the quotes part of the path (and break paths with spaces). Leave them bare.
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
WorkingDirectory="{root}"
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
StandardOutput=append:"{log_dir / "betdash-worker.log"}"
StandardError=append:"{log_dir / "betdash-worker.err.log"}"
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
WorkingDirectory="{root}"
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
StandardOutput=append:"{log_dir / "betdash-maintenance.log"}"
StandardError=append:"{log_dir / "betdash-maintenance.err.log"}"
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
    path = worker_service_path()
    if path.exists():
        path.unlink()
    # Also remove maintenance units
    maintenance_service = maintenance_service_path()
    if maintenance_service.exists():
        maintenance_service.unlink()
    maintenance_timer = maintenance_timer_path()
    if maintenance_timer.exists():
        maintenance_timer.unlink()
    daemon = _systemctl("daemon-reload")
    return {
        "ok": daemon.returncode == 0,
        "path": str(path),
        "stop_disable": stop.returncode,
        "daemon_reload": daemon.returncode,
        "stderr": "\n".join(x for x in [stop.stderr, daemon.stderr] if x).strip(),
    }


def service_status() -> dict[str, object]:
    if shutil.which("systemctl") is None:
        return {"ok": False, "error": "systemctl not found", "systemctl": False, "installed": False}
    # Check if the main service is installed
    service_path_var = service_path()
    service_installed = service_path_var.exists()

    # Check if the worker service is installed
    worker_path = worker_service_path()
    worker_installed = worker_path.exists()

    # Check if the maintenance service is installed
    maintenance_service_path_var = maintenance_service_path()
    maintenance_service_installed = maintenance_service_path_var.exists()

    # Check if the maintenance timer is installed
    maintenance_timer_path_var = maintenance_timer_path()
    maintenance_timer_installed = maintenance_timer_path_var.exists()

    # Get status of main service
    main_status = _systemctl(
        "show",
        SERVICE_NAME,
        "--property=LoadState,ActiveState,SubState,Description,EnabledState,UnitFileState",
    )

    # Get status of worker service
    worker_status = _systemctl(
        "show", WORKER_SERVICE_NAME, "--property=ActiveState,SubState,Description"
    )

    # Get status of maintenance service
    maintenance_status = _systemctl(
        "show", MAINTENANCE_SERVICE_NAME, "--property=ActiveState,SubState,Description"
    )

    # Get status of maintenance timer
    timer_status = _systemctl(
        "show", MAINTENANCE_TIMER_NAME, "--property=ActiveState,SubState,Description"
    )

    # Parse the status properties for the main service
    parsed_props = {}
    if main_status.stdout:
        for line in main_status.stdout.split("\n"):
            if "=" in line:
                key, value = line.split("=", 1)
                parsed_props[key] = value

    # ActiveState is a string, not a boolean.
    active_state = "inactive"
    if main_status.stdout:
        for line in main_status.stdout.split("\n"):
            if line.startswith("ActiveState="):
                active_state = line.split("=", 1)[1]
                break

    # EnabledState is a string, not a boolean.
    enabled_state = "disabled"
    if main_status.stdout:
        for line in main_status.stdout.split("\n"):
            if line.startswith("EnabledState="):
                enabled_state = line.split("=", 1)[1]
                break

    # If EnabledState is missing, fall back to systemctl is-enabled.
    if enabled_state == "disabled" and main_status.stdout:
        # Ask systemd for the real enabled state.
        is_enabled_result = _systemctl("is-enabled", SERVICE_NAME)
        if is_enabled_result.stdout and "enabled" in is_enabled_result.stdout.lower():
            enabled_state = "enabled"

    load_state = parsed_props.get("LoadState", "unknown")
    unit_file_state = parsed_props.get("UnitFileState", "unknown")
    service_ok = load_state == "loaded" and active_state == "active"

    return {
        "ok": service_ok,
        "systemctl": True,
        "installed": service_installed,
        "active": active_state,
        "enabled": enabled_state,
        "load_state": load_state,
        "unit_file_state": unit_file_state,
        "props": parsed_props,
        "rc": {"active": 0, "enabled": 0, "show": main_status.returncode},
        "service": {
            "installed": service_installed,
            "active": active_state,
            "load_state": load_state,
            "unit_file_state": unit_file_state,
            "ok": service_ok,
            "status": main_status.stdout.strip() if main_status.stdout else "unknown",
            "props": parsed_props,
            "rc": {"active": 0, "enabled": 0, "show": main_status.returncode},
        },
        "worker": {
            "installed": worker_installed,
            "active": "active" in worker_status.stdout.lower() if worker_status.stdout else False,
            "status": worker_status.stdout.strip() if worker_status.stdout else "unknown",
        },
        "maintenance": {
            "service": {
                "installed": maintenance_service_installed,
                "active": "active" in maintenance_status.stdout.lower()
                if maintenance_status.stdout
                else False,
                "status": maintenance_status.stdout.strip()
                if maintenance_status.stdout
                else "unknown",
            },
            "timer": {
                "installed": maintenance_timer_installed,
                "active": "active" in timer_status.stdout.lower() if timer_status.stdout else False,
                "status": timer_status.stdout.strip() if timer_status.stdout else "unknown",
            },
        },
    }
