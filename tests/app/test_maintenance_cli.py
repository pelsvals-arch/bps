from betdash.app import cli


def test_maintenance_flag_runs_maintenance(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "run_maintenance", lambda: calls.append("m") or {})
    assert cli.main(["--maintenance"]) == 0
    assert calls == ["m"]


def test_maintenance_flag_returns_nonzero_when_maintenance_reports_errors(monkeypatch):
    monkeypatch.setattr(cli, "run_maintenance", lambda: {"errors": ["boom"]})
    assert cli.main(["--maintenance"]) == 1


def test_maintenance_flag_returns_zero_when_maintenance_has_no_errors(monkeypatch):
    monkeypatch.setattr(cli, "run_maintenance", lambda: {"errors": []})
    assert cli.main(["--maintenance"]) == 0


def test_maintenance_typer_command_returns_nonzero_when_maintenance_reports_errors(monkeypatch):
    from typer.testing import CliRunner

    monkeypatch.setattr(cli, "run_maintenance", lambda: {"errors": ["boom"]})
    result = CliRunner().invoke(cli.app, ["maintenance"])
    assert result.exit_code == 1


def test_maintenance_report_flag_prints_report(monkeypatch, capsys):
    monkeypatch.setattr(cli, "read_maintenance_report", lambda path: {"created_at": "x"})
    assert cli.main(["--maintenance-report"]) == 0
    assert '"created_at"' in capsys.readouterr().out


def test_maintenance_report_flag_without_report(monkeypatch, capsys):
    from types import SimpleNamespace

    monkeypatch.setattr(cli, "Settings", lambda: SimpleNamespace(checkpoint_dir="x"))
    monkeypatch.setattr(cli, "read_maintenance_report", lambda path: None)
    assert cli.main(["--maintenance-report"]) == 0
    assert "Нет отчёта maintenance" in capsys.readouterr().out


def test_run_maintenance_module_builds_heavy_trainer(monkeypatch, tmp_path):
    from betdash.app import maintenance
    from betdash.config import Settings

    captured = {}

    class FakeRepository:
        def __init__(self, path, *, init=True):
            captured["repo_path"] = path
            captured["repo_init"] = init

    class FakeTrainer:
        def __init__(self, repository, settings, heavy_work=True):
            captured["heavy_work"] = heavy_work
            captured["repository"] = repository

        def run_maintenance(self):
            return {"ok": True}

    monkeypatch.setattr(maintenance, "Repository", FakeRepository)
    monkeypatch.setattr(maintenance, "Trainer", FakeTrainer)
    result = maintenance.run_maintenance(
        Settings(db_path=str(tmp_path / "b.sqlite"), checkpoint_dir=str(tmp_path / "ckpt"))
    )
    assert result == {"ok": True}
    assert captured["heavy_work"] is True
    assert captured["repo_init"] is False
