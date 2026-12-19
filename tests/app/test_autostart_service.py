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


def test_install_and_remove_autostart(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(autostart, "render_desktop", lambda: "[Desktop Entry]\n")

    path = autostart.install_autostart()

    assert path == tmp_path / "config" / "autostart" / "betdash-tray.desktop"
    assert path.read_text(encoding="utf-8") == "[Desktop Entry]\n"
    assert autostart.autostart_status()["installed"] is True

    removed = autostart.remove_autostart()

    assert removed == path
    assert not path.exists()


def test_remove_autostart_is_noop_when_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    path = autostart.remove_autostart()

    assert path == tmp_path / "config" / "autostart" / "betdash-tray.desktop"
    assert not path.exists()


def test_start_tray_now_spawns_process_with_src_on_pythonpath(monkeypatch, tmp_path):
    import os

    root = tmp_path / "Project"
    monkeypatch.setattr(autostart, "_project_root", lambda: root)
    monkeypatch.setattr(autostart, "_python_exec", lambda: "/opt/py/bin/python")
    monkeypatch.delenv("PYSTRAY_BACKEND", raising=False)
    captured = []
    monkeypatch.setattr(
        autostart.subprocess,
        "Popen",
        lambda cmd, **kwargs: captured.append((cmd, kwargs)) or object(),
    )

    monkeypatch.setenv("PYTHONPATH", "/existing")
    autostart.start_tray_now()

    cmd, kwargs = captured[-1]
    assert cmd == ["/opt/py/bin/python", "-m", "betdash.app", "--tray"]
    assert kwargs["cwd"] == str(root)
    assert kwargs["env"]["PYSTRAY_BACKEND"] == "appindicator"
    assert kwargs["env"]["PYTHONPATH"] == f"{root / 'src'}{os.pathsep}/existing"
    assert kwargs["start_new_session"] is True

    monkeypatch.delenv("PYTHONPATH")
    autostart.start_tray_now()

    assert captured[-1][1]["env"]["PYTHONPATH"] == str(root / "src")


def test_start_tray_now_returns_none_when_spawn_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(autostart, "_project_root", lambda: tmp_path)

    def boom(*args, **kwargs):
        raise OSError("no display")

    monkeypatch.setattr(autostart.subprocess, "Popen", boom)

    assert autostart.start_tray_now() is None


def test_service_unit_quotes_execstart_and_keeps_unquoted_paths(monkeypatch, tmp_path):
    root = tmp_path / "Project With Spaces"
    (root / "src/betdash/app").mkdir(parents=True)
    (root / "data/logs").mkdir(parents=True)
    monkeypatch.setattr(service, "_project_root", lambda: root)
    monkeypatch.setattr(service, "_python_exec", lambda: "/opt/py/bin/python")
    monkeypatch.setattr(service, "logs_dir", lambda: root / "data/logs")
    unit = service.render_unit()
    # systemd path settings consume the rest of the line, so quoting would
    # make the quotes part of the path and produce an unstartable unit.
    assert f"WorkingDirectory={root}\n" in unit
    assert f'WorkingDirectory="{root}"' not in unit
    assert f'Environment="PYTHONPATH={root / "src"}"\n' in unit
    assert (
        f'ExecStart="/opt/py/bin/python" -m streamlit run "{root / "src/betdash/app/dashboard_page.py"}"'
        in unit
    )
    assert f"StandardOutput=append:{root / 'data/logs/betdash-service.log'}\n" in unit
    assert f'StandardOutput=append:"{root / "data/logs/betdash-service.log"}"' not in unit
