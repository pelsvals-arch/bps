from __future__ import annotations

from typer.testing import CliRunner

from betdash.app import cli


def test_worker_command_runs_worker(monkeypatch):
    called = []
    monkeypatch.setattr(cli, "run_worker", lambda: called.append(True))

    result = CliRunner().invoke(cli.app, ["worker"])

    assert result.exit_code == 0
    assert called == [True]


def test_worker_argparse_flags(monkeypatch):
    called = []
    monkeypatch.setattr(cli, "run_worker", lambda: called.append("run"))
    monkeypatch.setattr(cli, "install_worker", lambda: called.append("install"))
    monkeypatch.setattr(cli, "remove_worker", lambda: called.append("remove"))

    assert cli.main(["--worker"]) == 0
    assert cli.main(["--install-worker"]) == 0
    assert cli.main(["--remove-worker"]) == 0
    assert called == ["run", "install", "remove"]
