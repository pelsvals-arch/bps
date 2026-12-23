import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from betdash.db.backup import backup_sqlite


def test_backup_sqlite_creates_consistent_copy(tmp_path):
    db = tmp_path / "src.sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO t(v) VALUES ('a')")
    conn.commit()
    conn.close()

    out = tmp_path / "backups" / "b.sqlite"
    res = backup_sqlite(db, out)
    assert res["ok"] is True
    assert out.exists()
    conn = sqlite3.connect(out)
    row = conn.execute("SELECT v FROM t").fetchone()
    conn.close()
    assert row[0] == "a"


def test_backup_missing_db(tmp_path):
    res = backup_sqlite(tmp_path / "missing.sqlite")
    assert res["ok"] is False
    assert res["error"] == "db_not_found"


def test_backup_defaults_to_backups_dir(tmp_path):
    db = tmp_path / "src.sqlite"
    sqlite3.connect(db).close()

    res = backup_sqlite(db)

    assert res["ok"] is True
    out = Path(res["backup_path"])
    assert out.parent == tmp_path / "backups"
    assert out.exists()


def test_backup_cli_non_destructive(tmp_path):
    db = tmp_path / "src.sqlite"
    sqlite3.connect(db).close()
    env = {**os.environ, "PYTHONPATH": "src", "DB_PATH": str(db)}
    out = tmp_path / "out.sqlite"
    r = subprocess.run(
        [sys.executable, "-m", "betdash.app", "backup", str(out)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(Path.cwd()),
    )
    assert r.returncode == 0, r.stderr + r.stdout
    payload = json.loads(r.stdout)
    assert payload["ok"] is True
    assert Path(payload["backup_path"]).exists()


def test_backup_keep_prunes_old_timestamped_backups(tmp_path):
    db = tmp_path / "src.sqlite"
    sqlite3.connect(db).close()
    backups = tmp_path / "backups"
    backups.mkdir()
    for i in range(3):
        path = backups / f"src-2026010{i + 1}T000000Z.sqlite"
        path.write_bytes(b"old")
        os.utime(path, (1_700_000_000 + i, 1_700_000_000 + i))

    res = backup_sqlite(db, keep=2)

    assert res["ok"] is True
    assert len(res["pruned"]) == 2
    assert len(list(backups.glob("src-*.sqlite"))) == 2


def test_backup_keep_rejects_non_positive(tmp_path):
    res = backup_sqlite(tmp_path / "src.sqlite", keep=0)

    assert res["ok"] is False
    assert res["error"] == "keep_must_be_positive"
