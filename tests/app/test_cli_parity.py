import json
import os
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

import betdash.app.__main__ as app_main
import betdash.cli as cli_main
from betdash.db.repository import Repository


def test_cli_shims_share_canonical_app():
    assert app_main.app is cli_main.app
    assert app_main.main is cli_main.main


def test_signals_parity_between_entrypoints(tmp_path, monkeypatch):
    db_path = tmp_path / "p.sqlite"
    repo = Repository(str(db_path))
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                "p1",
                "e1",
                "match_winner",
                "p1",
                0.60,
                2.0,
                "2026-01-01T10:00:00+00:00",
                "2026-01-01T10:00:00+00:00",
            ),
        )
    monkeypatch.setenv("DB_PATH", str(db_path))
    runner = CliRunner()
    a = runner.invoke(app_main.app, ["signals"])
    b = runner.invoke(cli_main.app, ["signals"])
    assert a.exit_code == 0
    assert b.exit_code == 0
    assert json.loads(a.output) == json.loads(b.output)


def test_check_subprocess_entrypoints(tmp_path):
    env = {**os.environ, "PYTHONPATH": "src", "DB_PATH": str(tmp_path / "missing.sqlite")}
    cmds = [
        [sys.executable, "-m", "betdash.app", "--check"],
        [sys.executable, "-m", "betdash.cli", "--check"],
    ]
    outputs = []
    for cmd in cmds:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(Path.cwd()))
        assert r.returncode == 0, r.stderr + r.stdout
        outputs.append(json.loads(r.stdout))
    assert outputs[0] == outputs[1]
    assert outputs[0]["db_exists"] is False


def test_invalid_arg_parity_subprocess(tmp_path):
    env = {**os.environ, "PYTHONPATH": "src", "DB_PATH": str(tmp_path / "missing.sqlite")}
    cmds = [
        [sys.executable, "-m", "betdash.app", "--no-such-flag"],
        [sys.executable, "-m", "betdash.cli", "--no-such-flag"],
    ]
    results = [
        subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(Path.cwd()))
        for cmd in cmds
    ]
    assert results[0].returncode != 0
    assert results[1].returncode != 0
    assert results[0].returncode == results[1].returncode


def test_doctor_parity_and_non_mutating(tmp_path):
    env = {**os.environ, "PYTHONPATH": "src", "DB_PATH": str(tmp_path / "missing.sqlite")}
    cmds = [
        [sys.executable, "-m", "betdash.app", "--doctor"],
        [sys.executable, "-m", "betdash.cli", "--doctor"],
    ]
    outputs = []
    for cmd in cmds:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(Path.cwd()))
        assert r.returncode == 0, r.stderr + r.stdout
        outputs.append(json.loads(r.stdout))
    # CI runners have no BetDash systemd services, so ok may legitimately be
    # false there. The parity contract is that both entrypoints report the
    # same health state; it must not require systemd to be installed.
    assert outputs[0]["ok"] == outputs[1]["ok"]
    assert outputs[0]["imports"] == outputs[1]["imports"]
    assert outputs[0]["db"]["db_exists"] is False
    assert not (tmp_path / "missing.sqlite").exists()
