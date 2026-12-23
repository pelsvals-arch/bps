from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

from _sqlite import sqlite_connection
from betdash.db.repository import init_db


def _load_dedup():
    path = Path(__file__).resolve().parents[2] / "scripts" / "dedup_canonical_events.py"
    spec = importlib.util.spec_from_file_location("dedup_canonical_events", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _seed(db: Path) -> None:
    init_db(str(db))
    pids = json.dumps(["name:a", "name:b"])
    with sqlite_connection(db) as conn:
        for uid in ("e1", "e2"):
            conn.execute(
                "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence,market_close_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (uid, "tennis", "ATP", pids, "2026-03-01T12:00:00+00:00", 1.0, None),
            )
            conn.execute(
                "INSERT INTO events(event_uid,sport,league,participant_ids,start_at,market_close_at,mapping_confidence,created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    uid,
                    "tennis",
                    "ATP",
                    pids,
                    "2026-03-01T12:00:00+00:00",
                    None,
                    1.0,
                    "2026-03-01T10:00:00+00:00",
                ),
            )
        # Give e2 more evidence so it wins.
        conn.execute(
            "INSERT INTO odds_snapshots(event_uid,bookmaker,market,outcome,odds_decimal,observed_at,adapter_version) "
            "VALUES ('e2','pari','match_winner','p1',2.0,'2026-03-01T11:00:00+00:00','v1')"
        )
        conn.commit()


def test_groups_detects_duplicate_canonical_events(tmp_path):
    dedup = _load_dedup()
    db = tmp_path / "dedup.sqlite"
    _seed(db)
    with sqlite_connection(db) as conn:
        conn.row_factory = sqlite3.Row
        groups = dedup.groups(conn)

    assert len(groups) == 1
    group = groups[0]
    assert group["winner"] == "e2"
    assert group["losers"] == ["e1"]
    assert group["conflicting_results"] is False


def test_apply_group_merges_duplicate_events_rows(tmp_path):
    dedup = _load_dedup()
    db = tmp_path / "dedup.sqlite"
    _seed(db)
    with sqlite_connection(db) as conn:
        conn.row_factory = sqlite3.Row
        group = dedup.groups(conn)[0]
        result = dedup.apply_group(conn, group)
        conn.commit()

        assert result["merged_losers"] == ["e1"]
        assert conn.execute("SELECT COUNT(*) FROM canonical_events").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
        assert conn.execute("SELECT event_uid FROM odds_snapshots").fetchone()[0] == "e2"
        assert conn.execute("SELECT COUNT(*) FROM events WHERE event_uid='e1'").fetchone()[0] == 0


def test_groups_flags_conflicting_result_scores(tmp_path):
    dedup = _load_dedup()
    db = tmp_path / "dedup.sqlite"
    _seed(db)
    with sqlite_connection(db) as conn:
        conn.execute(
            "INSERT INTO results(event_uid,participant_a,participant_b,score,source) "
            "VALUES ('e1','a','b','2-0','x')"
        )
        conn.execute(
            "INSERT INTO results(event_uid,participant_a,participant_b,score,source) "
            "VALUES ('e2','a','b','2-1','x')"
        )
        conn.commit()
        conn.row_factory = sqlite3.Row
        groups = dedup.groups(conn)

    assert len(groups) == 1
    assert groups[0]["conflicting_results"] is True


def test_apply_group_resolves_pk_conflicts_in_dependents(tmp_path):
    dedup = _load_dedup()
    db = tmp_path / "dedup.sqlite"
    _seed(db)
    with sqlite_connection(db) as conn:
        conn.execute(
            "CREATE TABLE event_observations ("
            "event_uid TEXT NOT NULL, source TEXT NOT NULL, observed_at TEXT NOT NULL, "
            "payload_hash TEXT, PRIMARY KEY (event_uid, source, observed_at, payload_hash))"
        )
        for uid in ("e1", "e2"):
            conn.execute(
                "INSERT INTO score_distributions(event_uid,model_run_id,provider,observed_at,"
                "distribution_json,p1_prob,blend_weight) "
                "VALUES (?, 'r1', 'empirical', '2026-03-01T10:00:00+00:00', '{}', 0.5, 0.5)",
                (uid,),
            )
            conn.execute(
                "INSERT INTO feature_values(event_uid,feature,value,source,as_of,transform_version) "
                "VALUES (?, 'elo', 1.0, 'x', '2026-03-01T10:00:00+00:00', 'v1')",
                (uid,),
            )
            conn.execute(
                "INSERT INTO prediction_result_links(prediction_event_uid,result_event_uid,confidence) "
                "VALUES (?, 'r1', 1.0)",
                (uid,),
            )
            conn.execute(
                "INSERT INTO event_observations(event_uid,source,observed_at,payload_hash) "
                "VALUES (?, 'live', '2026-03-01T10:00:00+00:00', 'h1')",
                (uid,),
            )
        conn.commit()
        conn.row_factory = sqlite3.Row
        group = dedup.groups(conn)[0]
        result = dedup.apply_group(conn, group)
        conn.commit()

        assert result["merged_losers"] == ["e1"]
        for table in (
            "events",
            "canonical_events",
            "score_distributions",
            "feature_values",
            "prediction_result_links",
            "event_observations",
        ):
            col = "prediction_event_uid" if table == "prediction_result_links" else "event_uid"
            left = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {col}='e1'").fetchone()[0]
            assert left == 0, table


def test_dedup_canonical_events_wrapper_dry_run_and_apply(tmp_path):
    from betdash.db.canonical_dedup import dedup_canonical_events

    db = tmp_path / "dedup.sqlite"
    _seed(db)

    dry = dedup_canonical_events(db, dry_run=True)
    assert dry["ok"] is True
    assert dry["mode"] == "dry_run"
    assert dry["mergeable_groups"] == 1

    applied = dedup_canonical_events(db, dry_run=False)
    assert applied["ok"] is True
    assert applied["mode"] == "apply"
    assert applied["merged_losers"] == 1

    assert dedup_canonical_events(db, dry_run=True)["mergeable_groups"] == 0
    missing = dedup_canonical_events(tmp_path / "missing.sqlite")
    assert missing["ok"] is False
    assert missing["error"] == "db_not_found"


def test_audit_reports_duplicate_event_groups(tmp_path):
    from betdash.db.maintenance import audit_db

    db = tmp_path / "audit-dedup.sqlite"
    _seed(db)

    report = audit_db(db)

    assert report["duplicate_event_groups"] == 1
    assert report["duplicate_event_conflicts"] == 0
