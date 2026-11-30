import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import betdash.app.cli as cli
from betdash.config import Settings


def test_check_does_not_create_missing_db(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "missing.sqlite"
    monkeypatch.setattr(cli, "Settings", lambda: Settings(db_path=str(db_path)))
    rc = cli.main(["--check"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["db_exists"] is False
    assert payload["snapshots"] == 0
    assert payload.get("version")
    assert not Path(db_path).exists()


def test_check_uses_read_only_uri_and_does_not_create_sidecars(tmp_path):
    db_path = tmp_path / "existing.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE odds_snapshots(id INTEGER)")
    conn.execute("CREATE TABLE predictions(id INTEGER)")
    conn.execute("CREATE TABLE adapter_health(bookmaker TEXT)")
    conn.commit()
    conn.close()

    env = {**__import__("os").environ, "PYTHONPATH": "src", "DB_PATH": str(db_path)}
    r = subprocess.run(
        [sys.executable, "-m", "betdash.app", "--check"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(Path.cwd()),
    )
    assert r.returncode == 0, r.stderr
    payload = json.loads(r.stdout)
    assert payload["db_exists"] is True
    assert payload["db_readable"] is True
    assert payload.get("degraded_adapters") == 0
    assert payload.get("adapter_errors") == 0
    assert payload.get("rows_parsed") == 0
    assert payload.get("rows_dropped") == 0
    assert payload.get("parse_errors") == 0
    assert not Path(str(db_path) + "-wal").exists()
    assert not Path(str(db_path) + "-shm").exists()
    assert not Path(str(db_path) + "-journal").exists()
