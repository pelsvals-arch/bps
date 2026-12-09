from __future__ import annotations

from betdash.app import service


def test_worker_unit_quotes_pythonpath_and_uses_worker_mode(monkeypatch, tmp_path):
    root = tmp_path / "Project With Spaces"
    (root / "src/betdash/app").mkdir(parents=True)
    (root / "data/logs").mkdir(parents=True)
    monkeypatch.setattr(service, "_project_root", lambda: root)
    monkeypatch.setattr(service, "_python_exec", lambda: "/opt/py/bin/python")
    monkeypatch.setattr(service, "logs_dir", lambda: root / "data/logs")

    unit = service.render_worker_unit()

    assert f'Environment="PYTHONPATH={root / "src"}"\n' in unit
    assert 'ExecStart="/opt/py/bin/python" -m betdash.app --worker\n' in unit
    assert "Restart=always\n" in unit


def test_worker_unit_pins_db_path_from_environment(monkeypatch, tmp_path):
    root = tmp_path / "Project With Spaces"
    (root / "src/betdash/app").mkdir(parents=True)
    monkeypatch.setattr(service, "_project_root", lambda: root)
    monkeypatch.setattr(service, "_python_exec", lambda: "/opt/py/bin/python")
    monkeypatch.setattr(service, "logs_dir", lambda: root / "data/logs")
    monkeypatch.setenv("DB_PATH", "/home/bfg/Real Project/data/betdash.sqlite")

    unit = service.render_worker_unit()

    assert 'Environment="DB_PATH=/home/bfg/Real Project/data/betdash.sqlite"\n' in unit


def test_dashboard_unit_pins_db_path_from_environment(monkeypatch, tmp_path):
    root = tmp_path / "Project With Spaces"
    (root / "src/betdash/app").mkdir(parents=True)
    monkeypatch.setattr(service, "_project_root", lambda: root)
    monkeypatch.setattr(service, "_python_exec", lambda: "/opt/py/bin/python")
    monkeypatch.setattr(service, "logs_dir", lambda: root / "data/logs")
    monkeypatch.setenv("DB_PATH", "/home/bfg/Real Project/data/betdash.sqlite")

    assert (
        'Environment="DB_PATH=/home/bfg/Real Project/data/betdash.sqlite"\n'
        in service.render_unit()
    )


def test_dashboard_unit_disables_internal_workers(monkeypatch, tmp_path):
    root = tmp_path / "Project With Spaces"
    (root / "src/betdash/app").mkdir(parents=True)
    monkeypatch.setattr(service, "_project_root", lambda: root)
    monkeypatch.setattr(service, "_python_exec", lambda: "/opt/py/bin/python")
    monkeypatch.setattr(service, "logs_dir", lambda: root / "data/logs")

    assert "Environment=DASHBOARD_WORKERS_ENABLED=0\n" in service.render_unit()


def test_worker_unit_sets_memory_limits(monkeypatch, tmp_path):
    root = tmp_path / "Project With Spaces"
    (root / "src/betdash/app").mkdir(parents=True)
    monkeypatch.setattr(service, "_project_root", lambda: root)
    monkeypatch.setattr(service, "_python_exec", lambda: "/opt/py/bin/python")
    monkeypatch.setattr(service, "logs_dir", lambda: root / "data/logs")

    unit = service.render_worker_unit()

    assert "MemoryHigh=3700M\n" in unit
    assert "MemoryMax=4G\n" in unit
    assert "MemorySwapMax=1G\n" in unit
    assert "TimeoutStopSec=30\n" in unit


def test_dashboard_unit_has_no_memory_limits(monkeypatch, tmp_path):
    root = tmp_path / "Project With Spaces"
    (root / "src/betdash/app").mkdir(parents=True)
    monkeypatch.setattr(service, "_project_root", lambda: root)
    monkeypatch.setattr(service, "_python_exec", lambda: "/opt/py/bin/python")
    monkeypatch.setattr(service, "logs_dir", lambda: root / "data/logs")

    unit = service.render_unit()

    assert "MemoryHigh=" not in unit
    assert "MemoryMax=" not in unit
    assert "MemorySwapMax=" not in unit
