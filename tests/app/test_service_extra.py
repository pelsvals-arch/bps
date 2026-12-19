from __future__ import annotations

import subprocess

import pytest

from betdash.app import service


def _proc(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.fixture
def xdg(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("DB_PATH", raising=False)
    return tmp_path / "config"


def test_path_helpers_follow_xdg_and_project_root(xdg) -> None:
    assert service.service_path() == xdg / "systemd" / "user" / service.SERVICE_NAME
    assert service.worker_service_path() == xdg / "systemd" / "user" / service.WORKER_SERVICE_NAME
    assert service.logs_dir().name == "logs"
    assert service.logs_dir().parent.name == "data"


def test_systemctl_builds_user_command(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(cmd)
        return _proc()

    monkeypatch.setattr(service.subprocess, "run", fake_run)
    result = service._systemctl("is-active", service.SERVICE_NAME)

    assert result.returncode == 0
    assert calls == [["systemctl", "--user", "is-active", service.SERVICE_NAME]]


def test_install_service_without_systemctl(xdg, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.shutil, "which", lambda name: None)
    assert service.install_service() == {"ok": False, "error": "systemctl not found"}


def test_install_service_without_enabling(xdg, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.shutil, "which", lambda name: "/usr/bin/systemctl")
    calls: list[tuple[str, ...]] = []

    def fake_systemctl(*args: str, check: bool = False) -> subprocess.CompletedProcess:
        calls.append(args)
        return _proc()

    monkeypatch.setattr(service, "_systemctl", fake_systemctl)
    result = service.install_service(enable_now=False)

    assert result["ok"] is True
    assert result["enable"] is None
    assert result["start"] is None
    assert calls == [("daemon-reload",)]
    assert service.service_path().read_text(encoding="utf-8") == service.render_unit()


def test_install_service_reports_failing_enable(xdg, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.shutil, "which", lambda name: "/usr/bin/systemctl")

    def fake_systemctl(*args: str, check: bool = False) -> subprocess.CompletedProcess:
        if args[0] == "enable":
            return _proc(returncode=1, stderr="enable failed")
        return _proc()

    monkeypatch.setattr(service, "_systemctl", fake_systemctl)
    result = service.install_service(enable_now=True)

    assert result["ok"] is False
    assert result["enable"] == 1
    assert result["stderr"] == "enable failed"


def test_remove_service_without_systemctl(xdg, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.shutil, "which", lambda name: None)
    assert service.remove_service() == {"ok": False, "error": "systemctl not found"}


def test_remove_service_deletes_unit(xdg, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.shutil, "which", lambda name: "/usr/bin/systemctl")
    path = service.service_path()
    path.parent.mkdir(parents=True)
    path.write_text("unit", encoding="utf-8")

    def fake_systemctl(*args: str, check: bool = False) -> subprocess.CompletedProcess:
        return _proc(returncode=0 if args[0] == "daemon-reload" else 0, stderr="")

    monkeypatch.setattr(service, "_systemctl", fake_systemctl)
    result = service.remove_service()

    assert result["ok"] is True
    assert not path.exists()


def test_install_worker_without_systemctl(xdg, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.shutil, "which", lambda name: None)
    assert service.install_worker() == {"ok": False, "error": "systemctl not found"}


def test_install_worker_writes_unit_and_reports_failing_start(
    xdg, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service.shutil, "which", lambda name: "/usr/bin/systemctl")

    def fake_systemctl(*args: str, check: bool = False) -> subprocess.CompletedProcess:
        if args[0] == "restart":
            return _proc(returncode=2, stderr="restart failed")
        return _proc()

    monkeypatch.setattr(service, "_systemctl", fake_systemctl)
    result = service.install_worker(enable_now=True)

    assert result["ok"] is False
    assert result["start"] == 2
    assert result["stderr"] == "restart failed"
    assert service.worker_service_path().read_text(encoding="utf-8") == (
        service.render_worker_unit()
    )


def test_remove_worker_without_systemctl(xdg, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.shutil, "which", lambda name: None)
    assert service.remove_worker() == {"ok": False, "error": "systemctl not found"}


def test_remove_worker_deletes_unit(xdg, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.shutil, "which", lambda name: "/usr/bin/systemctl")
    path = service.worker_service_path()
    path.parent.mkdir(parents=True)
    path.write_text("unit", encoding="utf-8")
    monkeypatch.setattr(service, "_systemctl", lambda *args, check=False: _proc())

    result = service.remove_worker()

    assert result["ok"] is True
    assert not path.exists()


def test_remove_worker_deletes_maintenance_units(xdg, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.shutil, "which", lambda name: "/usr/bin/systemctl")
    worker = service.worker_service_path()
    worker.parent.mkdir(parents=True)
    worker.write_text("unit", encoding="utf-8")
    maintenance_service = service.maintenance_service_path()
    maintenance_timer = service.maintenance_timer_path()
    maintenance_service.write_text("unit", encoding="utf-8")
    maintenance_timer.write_text("unit", encoding="utf-8")
    monkeypatch.setattr(service, "_systemctl", lambda *args, check=False: _proc())

    result = service.remove_worker()

    assert result["ok"] is True
    assert not maintenance_service.exists()
    assert not maintenance_timer.exists()


def test_service_status_without_systemctl(xdg, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.shutil, "which", lambda name: None)
    status = service.service_status()

    assert status["systemctl"] is False
    assert status["installed"] is False


def test_service_status_parses_show_properties(xdg, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.shutil, "which", lambda name: "/usr/bin/systemctl")
    path = service.service_path()
    path.parent.mkdir(parents=True)
    path.write_text("unit", encoding="utf-8")

    def fake_systemctl(*args: str, check: bool = False) -> subprocess.CompletedProcess:
        if args[0] == "is-active":
            return _proc(stdout="active\n")
        if args[0] == "is-enabled":
            return _proc(stdout="enabled\n")
        return _proc(
            stdout=(
                "LoadState=loaded\nActiveState=active\nSubState=running\n"
                "UnitFileState=enabled\nMainPID=42\n"
            )
        )

    monkeypatch.setattr(service, "_systemctl", fake_systemctl)
    status = service.service_status()

    assert status["installed"] is True
    assert status["active"] == "active"
    assert status["enabled"] == "enabled"
    assert status["ok"] is True
    assert status["load_state"] == "loaded"
    assert status["unit_file_state"] == "enabled"
    assert status["props"] == {
        "LoadState": "loaded",
        "ActiveState": "active",
        "SubState": "running",
        "UnitFileState": "enabled",
        "MainPID": "42",
    }
    assert status["rc"] == {"active": 0, "enabled": 0, "show": 0}


def test_service_status_ok_false_for_bad_unit(xdg, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.shutil, "which", lambda name: "/usr/bin/systemctl")
    path = service.service_path()
    path.parent.mkdir(parents=True)
    path.write_text("unit", encoding="utf-8")

    def fake_systemctl(*args: str, check: bool = False) -> subprocess.CompletedProcess:
        if args[0] == "is-enabled":
            return _proc(stdout="enabled\n")
        return _proc(
            stdout=(
                "LoadState=error\nActiveState=inactive\nSubState=dead\n"
                "UnitFileState=enabled\nMainPID=0\n"
            )
        )

    monkeypatch.setattr(service, "_systemctl", fake_systemctl)
    status = service.service_status()

    assert status["ok"] is False
    assert status["load_state"] == "error"
    assert status["active"] == "inactive"
    assert status["service"]["ok"] is False


def test_maintenance_unit_allows_long_heavy_runs(xdg) -> None:
    unit, _timer = service.render_maintenance_units()

    assert "MemoryMax=12G" in unit
    assert "MemorySwapMax=4G" in unit
    assert "TimeoutStartSec=2h" in unit
