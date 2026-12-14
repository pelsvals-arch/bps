from betdash.app import service


def test_worker_unit_has_tight_memory_limits():
    unit = service.render_worker_unit()
    assert "MemoryHigh=3700M" in unit
    assert "MemoryMax=4G" in unit
    assert "MemorySwapMax=1G" in unit


def test_maintenance_units_render():
    unit, timer = service.render_maintenance_units()
    assert "-m betdash.app --maintenance" in unit
    assert "Type=oneshot" in unit
    assert "MemoryHigh=8G" in unit
    assert "MemoryMax=12G" in unit
    assert "MemorySwapMax=4G" in unit
    assert "TimeoutStartSec=2h" in unit
    assert "OnCalendar=*-*-* 04:30:00" in timer
    assert "Persistent=true" in timer


class _Result:
    returncode = 0
    stderr = ""


def test_install_worker_installs_maintenance_timer(monkeypatch, tmp_path):
    commands = []

    def _fake_systemctl(*args):
        commands.append(args)
        return _Result()

    monkeypatch.setattr(service, "_systemctl", _fake_systemctl)
    monkeypatch.setattr(service, "_user_systemd_dir", lambda: tmp_path)
    service.install_worker()
    assert (tmp_path / service.MAINTENANCE_TIMER_NAME).exists()
    assert ("enable", "--now", service.MAINTENANCE_TIMER_NAME) in commands
