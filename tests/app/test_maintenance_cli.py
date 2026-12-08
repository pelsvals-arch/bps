from betdash.app import cli


def test_maintenance_flag_runs_maintenance(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "run_maintenance", lambda: calls.append("m") or {})
    assert cli.main(["--maintenance"]) == 0
    assert calls == ["m"]


def test_maintenance_report_flag_prints_report(monkeypatch, capsys):
    monkeypatch.setattr(cli, "read_maintenance_report", lambda path: {"created_at": "x"})
    assert cli.main(["--maintenance-report"]) == 0
    assert '"created_at"' in capsys.readouterr().out
