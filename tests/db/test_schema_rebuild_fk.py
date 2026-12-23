from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from betdash.db.repository import Repository


def _build_fk_db(tmp_path: Path) -> Path:
    schema = Path(__file__).resolve().parents[2] / "src" / "betdash" / "db" / "schema_rebuild.sql"
    db = tmp_path / "fk.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(schema.read_text(encoding="utf-8"))
    conn.commit()
    conn.close()
    return db


def _prediction(model_run_id: str | None) -> dict[str, object]:
    return {
        "prediction_id": "p1",
        "model_run_id": model_run_id,
        "event_uid": "e1",
        "market": "match_winner",
        "outcome": "p1",
        "model_prob": 0.6,
        "odds_decimal": 2.0,
        "observed_at": "2026-03-01T10:00:00+00:00",
        "event_start_at": "2026-03-01T12:00:00+00:00",
    }


def test_rebuild_schema_supports_core_write_paths(tmp_path):
    db = _build_fk_db(tmp_path)
    repo = Repository(str(db), init=False)
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO model_runs(run_id,features_version,created_at,metrics_json) "
            "VALUES ('r1','v1','2026-03-01T00:00:00+00:00','{}')"
        )
        conn.commit()

    assert repo.save_predictions([_prediction("r1")]) == 1
    assert (
        repo.save_score_distributions(
            [
                {
                    "event_uid": "e1",
                    "model_run_id": "r1",
                    "provider": "empirical",
                    "observed_at": "2026-03-01T10:00:00+00:00",
                    "distribution_json": "{}",
                    "p1_prob": 0.5,
                }
            ]
        )
        == 1
    )

    with repo.connection() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_rebuild_schema_enforces_prediction_model_run_foreign_key(tmp_path):
    db = _build_fk_db(tmp_path)
    repo = Repository(str(db), init=False)

    with pytest.raises(sqlite3.IntegrityError):
        repo.save_predictions([_prediction("missing-run")])

    with repo.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] == 0


def test_rebuild_schema_cascades_prediction_outcomes(tmp_path):
    db = _build_fk_db(tmp_path)
    repo = Repository(str(db), init=False)
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO model_runs(run_id,features_version,created_at,metrics_json) "
            "VALUES ('r1','v1','2026-03-01T00:00:00+00:00','{}')"
        )
        conn.execute(
            "INSERT INTO predictions(prediction_id,model_run_id,event_uid,market,outcome,"
            "model_prob,observed_at,created_at) "
            "VALUES ('p1','r1','e1','match_winner','p1',0.6,'2026-03-01T10:00:00+00:00',"
            "'2026-03-01T10:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,model_prob,"
            "actual,brier,log_loss,settled_at) "
            "VALUES ('p1','e1','match_winner','p1',0.6,1,0.16,0.51,'2026-03-01T13:00:00+00:00')"
        )
        conn.commit()

        conn.execute("DELETE FROM predictions WHERE prediction_id='p1'")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM prediction_outcomes").fetchone()[0] == 0


def test_write_model_run_upsert_keeps_dependents(tmp_path):
    from types import SimpleNamespace

    from betdash.models.trainer import ModelRun, Trainer

    db = _build_fk_db(tmp_path)
    stub = SimpleNamespace(repo=Repository(str(db), init=False))
    run = ModelRun(
        run_id="r1",
        features_version="v1",
        created_at="2026-03-01T00:00:00+00:00",
    )
    Trainer._write_model_run(stub, run, {"a": 1})

    stub.repo.save_score_distributions(
        [
            {
                "event_uid": "e1",
                "model_run_id": "r1",
                "provider": "empirical",
                "observed_at": "2026-03-01T10:00:00+00:00",
                "distribution_json": "{}",
                "p1_prob": 0.5,
            }
        ]
    )

    # Re-writing the same run must update in place, not REPLACE (which would
    # cascade-delete score distributions under the FK schema).
    Trainer._write_model_run(stub, run, {"a": 2})

    with stub.repo.connection() as conn:
        rows = conn.execute("SELECT metrics_json FROM model_runs WHERE run_id='r1'").fetchall()
        scores = conn.execute("SELECT COUNT(*) FROM score_distributions").fetchone()[0]
    assert len(rows) == 1
    assert rows[0][0] == '{"a": 2}'
    assert scores == 1


def test_rebuild_schema_keeps_snapshot_source_scope(tmp_path):
    db = _build_fk_db(tmp_path)
    conn = sqlite3.connect(db)
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(odds_snapshots)")}
    finally:
        conn.close()
    assert "source_scope" in cols
