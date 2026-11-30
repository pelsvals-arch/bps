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
    assert f'ExecStart="/opt/py/bin/python" -m betdash.app --worker\n' in unit
    assert "Restart=always\n" in unit


def test_dashboard_unit_disables_internal_workers(monkeypatch, tmp_path):
    root = tmp_path / "Project With Spaces"
    (root / "src/betdash/app").mkdir(parents=True)
    monkeypatch.setattr(service, "_project_root", lambda: root)
    monkeypatch.setattr(service, "_python_exec", lambda: "/opt/py/bin/python")
    monkeypatch.setattr(service, "logs_dir", lambda: root / "data/logs")

    assert "Environment=DASHBOARD_WORKERS_ENABLED=0\n" in service.render_unit()
