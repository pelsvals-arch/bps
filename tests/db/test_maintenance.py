import json
from datetime import datetime, timedelta, timezone

import betdash.app.cli as cli
from betdash.config import Settings
from betdash.db.maintenance import prune_old_snapshots
from betdash.db.repository import Repository, Snapshot


def _snap(ts, uid="e1"):
    return Snapshot(
        event_uid=uid,
        bookmaker="bk",
        market="m",
        outcome="o",
        odds_decimal=2.0,
        observed_at=ts,
        source_event_id="s1",
        adapter_version="v1",
    )


def test_prune_old_snapshots_dry_run(tmp_path):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    recent = datetime.now(timezone.utc) - timedelta(days=1)
    repo.save_snapshots([_snap(old, "old"), _snap(recent, "new")])
    res = prune_old_snapshots(db, keep_days=90, dry_run=True)
    assert res["ok"] is True
    assert res["candidates"] == 1
    assert res["deleted"] == 0
    with repo.connection() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM odds_snapshots").fetchone()["c"]
    assert n == 2


def test_prune_old_snapshots_deletes(tmp_path):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    recent = datetime.now(timezone.utc) - timedelta(days=1)
    repo.save_snapshots([_snap(old, "old"), _snap(recent, "new")])
    res = prune_old_snapshots(db, keep_days=90, dry_run=False)
    assert res["ok"] is True
    assert res["deleted"] == 1
    with repo.connection() as conn:
        rows = conn.execute("SELECT event_uid FROM odds_snapshots").fetchall()
    assert [r["event_uid"] for r in rows] == ["new"]


def test_prune_cli(tmp_path, monkeypatch, capsys):
    db = tmp_path / "t.sqlite"
    repo = Repository(str(db))
    old = datetime.now(timezone.utc) - timedelta(days=120)
    repo.save_snapshots([_snap(old, "old")])
    monkeypatch.setattr(cli, "Settings", lambda: Settings(db_path=str(db)))
    rc = cli.main(["--prune-snapshots", "--keep-days", "90", "--dry-run"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["candidates"] == 1
