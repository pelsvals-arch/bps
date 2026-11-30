from betdash.app import autostart, service


def test_autostart_exec_quotes_paths_and_sets_backend(monkeypatch, tmp_path):
    root = tmp_path / "Project With Spaces"
    (root / "src/betdash/app/assets").mkdir(parents=True)
    monkeypatch.setattr(autostart, "_project_root", lambda: root)
    monkeypatch.setattr(autostart, "_python_exec", lambda: "/opt/py/bin/python")
    cmd = autostart._exec_command()
    assert "PYSTRAY_BACKEND=appindicator" in cmd
    assert f'PYTHONPATH="{root / "src"}"' in cmd
    assert f'"{"/opt/py/bin/python"}" -m betdash.app --tray' in cmd
    desktop = autostart.render_desktop()
    assert f"Exec={cmd}\n" in desktop


def test_service_unit_quotes_execstart_and_keeps_unquoted_paths(monkeypatch, tmp_path):
    root = tmp_path / "Project With Spaces"
    (root / "src/betdash/app").mkdir(parents=True)
    (root / "data/logs").mkdir(parents=True)
    monkeypatch.setattr(service, "_project_root", lambda: root)
    monkeypatch.setattr(service, "_python_exec", lambda: "/opt/py/bin/python")
    monkeypatch.setattr(service, "logs_dir", lambda: root / "data/logs")
    unit = service.render_unit()
    assert f"WorkingDirectory={root}\n" in unit
    assert f'Environment="PYTHONPATH={root / "src"}"\n' in unit
    assert (
        f'ExecStart="/opt/py/bin/python" -m streamlit run "{root / "src/betdash/app/dashboard_page.py"}"'
        in unit
    )
    assert f"StandardOutput=append:{root / 'data/logs/betdash-service.log'}\n" in unit
