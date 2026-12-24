from __future__ import annotations

import sys
from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi.testclient import TestClient

from betdash.app.api import app
from betdash.db.repository import Repository


def _client() -> TestClient:
    return TestClient(app)


def _repo(tmp_path) -> Repository:
    repo = Repository(str(tmp_path / "t.sqlite"))
    return repo


def test_health_returns_ok():
    client = _client()
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "utcnow" in data


def test_status_returns_repo_status(tmp_path):
    _repo(tmp_path)
    client = _client()
    response = client.get(f"/status?db_path={tmp_path / 't.sqlite'}")
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert "db_path" in data
    assert "utcnow" in data


def test_adapters_returns_list(tmp_path):
    _repo(tmp_path)
    client = _client()
    response = client.get(f"/adapters?db_path={tmp_path / 't.sqlite'}")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_predictions_returns_list(tmp_path):
    _repo(tmp_path)
    client = _client()
    response = client.get(f"/predictions?db_path={tmp_path / 't.sqlite'}")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_signals_returns_list(tmp_path):
    _repo(tmp_path)
    client = _client()
    response = client.get(f"/signals?db_path={tmp_path / 't.sqlite'}")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_runs_returns_list(tmp_path):
    _repo(tmp_path)
    client = _client()
    response = client.get(f"/runs?db_path={tmp_path / 't.sqlite'}")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_runs_respects_limit(tmp_path):
    _repo(tmp_path)
    client = _client()
    response = client.get(f"/runs?db_path={tmp_path / 't.sqlite'}&limit=3")
    assert response.status_code == 200
    assert len(response.json()) <= 3


def test_runs_limit_above_max_rejected(tmp_path):
    _repo(tmp_path)
    client = _client()
    response = client.get(f"/runs?db_path={tmp_path / 't.sqlite'}&limit=999")
    assert response.status_code == 422


def test_metrics_returns_shape(tmp_path):
    _repo(tmp_path)
    client = _client()
    response = client.get(f"/metrics?db_path={tmp_path / 't.sqlite'}")
    assert response.status_code == 200
    data = response.json()
    assert "run_id" in data
    assert "created_at" in data
    assert "metrics" in data
    assert isinstance(data["metrics"], dict)


def test_metrics_empty_db_returns_empty_metrics(tmp_path):
    _repo(tmp_path)
    client = _client()
    response = client.get(f"/metrics?db_path={tmp_path / 't.sqlite'}")
    assert response.status_code == 200
    data = response.json()
    assert data["run_id"] is None
    assert data["created_at"] is None
    assert data["metrics"] == {}


def test_predictions_limit_above_max_rejected(tmp_path):
    _repo(tmp_path)
    client = _client()
    response = client.get(f"/predictions?db_path={tmp_path / 't.sqlite'}&limit=999")
    assert response.status_code == 422


def test_signals_limit_above_max_rejected(tmp_path):
    _repo(tmp_path)
    client = _client()
    response = client.get(f"/signals?db_path={tmp_path / 't.sqlite'}&limit=999")
    assert response.status_code == 422


def test_signals_min_edge_out_of_range_rejected(tmp_path):
    _repo(tmp_path)
    client = _client()
    response = client.get(f"/signals?db_path={tmp_path / 't.sqlite'}&min_edge=2.0")
    assert response.status_code == 422


def test_runs_includes_key_fields(tmp_path):
    _repo(tmp_path)
    client = _client()
    response = client.get(f"/runs?db_path={tmp_path / 't.sqlite'}")
    assert response.status_code == 200
    for item in response.json():
        assert "run_id" in item
        assert "created_at" in item
        assert "model_backend" in item
        assert "oof_brier" in item
        assert "edge_verdict" in item


def test_metrics_returns_seeded_run_data(tmp_path):
    repo = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            """
            INSERT INTO model_runs(run_id, features_version, created_at, metrics_json)
            VALUES (?, ?, ?, ?)
            """,
            (
                "run-123",
                "baseline-v3",
                "2026-12-22T10:00:00+00:00",
                '{"model_backend":"lightgbm","oof_brier":0.25,"oof_log_loss":0.68,"oof_hit_rate":0.55,"edge_verdict":{"model_beats_market_log_loss":true}}',
            ),
        )
    client = _client()
    response = client.get(f"/metrics?db_path={tmp_path / 't.sqlite'}")
    assert response.status_code == 200
    data = response.json()
    assert data["run_id"] == "run-123"
    assert data["metrics"]["model_backend"] == "lightgbm"
    assert data["metrics"]["oof_brier"] == 0.25
    assert data["metrics"]["edge_verdict"]["model_beats_market_log_loss"] is True


def test_runs_returns_seeded_run_data(tmp_path):
    repo = _repo(tmp_path)
    with repo.connection() as conn:
        conn.execute(
            """
            INSERT INTO model_runs(run_id, features_version, created_at, metrics_json)
            VALUES (?, ?, ?, ?)
            """,
            (
                "run-456",
                "baseline-v3",
                "2026-12-22T11:00:00+00:00",
                '{"model_backend":"logreg","oof_brier":0.26,"oof_log_loss":0.69,"oof_hit_rate":0.54,"edge_verdict":{"model_beats_market_log_loss":false}}',
            ),
        )
    client = _client()
    response = client.get(f"/runs?db_path={tmp_path / 't.sqlite'}")
    assert response.status_code == 200
    items = response.json()
    assert len(items) == 1
    assert items[0]["run_id"] == "run-456"
    assert items[0]["model_backend"] == "logreg"
    assert items[0]["oof_brier"] == 0.26
    assert items[0]["edge_verdict"]["model_beats_market_log_loss"] is False


def _seed_prediction(repo: Repository, **overrides: object) -> None:
    row = {
        "prediction_id": "pred-1",
        "model_run_id": "run-a",
        "event_uid": "e1",
        "market": "match_winner",
        "outcome": "p1",
        "line": None,
        "model_prob": 0.6,
        "odds_decimal": 2.0,
        "bookmaker": "b1",
        "observed_at": "2026-12-22T10:00:00+00:00",
        "event_start_at": "2026-12-23T10:00:00+00:00",
        "raw_model_prob": None,
        "market_prob": None,
        "market_coverage": None,
        "market_observed_at": None,
        "reasons_json": None,
        "clv": None,
    }
    row.update(overrides)
    cols = ", ".join(row)
    placeholders = ", ".join("?" for _ in row)
    with repo.connection() as conn:
        conn.execute(
            f"INSERT INTO predictions({cols}) VALUES ({placeholders})",
            tuple(row.values()),
        )


def test_predictions_decodes_reasons_and_filters_by_run(tmp_path):
    repo = _repo(tmp_path)
    _seed_prediction(repo, reasons_json='["edge found", "  "]')
    _seed_prediction(
        repo,
        prediction_id="pred-2",
        event_uid="e2",
        observed_at="2026-12-22T11:00:00+00:00",
        reasons_json="{not-json",
    )
    _seed_prediction(
        repo,
        prediction_id="pred-3",
        event_uid="e3",
        model_run_id="run-b",
        observed_at="2026-12-22T12:00:00+00:00",
        reasons_json='{"not": "a list"}',
    )
    client = _client()
    base = f"/predictions?db_path={tmp_path / 't.sqlite'}"

    all_rows = client.get(base).json()
    assert len(all_rows) == 3
    by_event = {row["event_uid"]: row for row in all_rows}
    assert by_event["e1"]["reasons"] == ["edge found"]
    assert by_event["e2"]["reasons"] == []
    assert by_event["e3"]["reasons"] == []
    assert "reasons_json" not in by_event["e1"]

    filtered = client.get(f"{base}&model_run_id=run-a").json()
    assert {row["event_uid"] for row in filtered} == {"e1", "e2"}


def test_signals_dedup_legacy_gate_and_odds_floor(tmp_path):
    repo = _repo(tmp_path)
    # Legacy row (no raw/market probs): edge = 0.6 - 1/2.0 = 0.10 >= 0.03.
    _seed_prediction(repo, observed_at="2026-12-22T12:00:00+00:00")
    # Same key (event/market/line/outcome) with earlier observed_at: deduped.
    _seed_prediction(
        repo,
        prediction_id="pred-dup",
        model_prob=0.95,
        observed_at="2026-12-22T09:00:00+00:00",
    )
    # odds <= 1.0 cannot produce a signal.
    _seed_prediction(repo, prediction_id="pred-floor", event_uid="e2", odds_decimal=1.0)
    # Legacy edge 0.51 - 0.5 = 0.01 < default min_edge, passes at min_edge=0.
    _seed_prediction(
        repo,
        prediction_id="pred-thin",
        event_uid="e3",
        model_prob=0.51,
        observed_at="2026-12-22T13:00:00+00:00",
    )
    client = _client()
    base = f"/signals?db_path={tmp_path / 't.sqlite'}"

    out = client.get(base).json()
    assert [row["prediction_id"] for row in out] == ["pred-1"]
    assert out[0]["edge_status"] == "legacy_implied"
    assert out[0]["edge_pct"] == 10.0
    assert out[0]["model_p"] == 0.6

    out_zero = client.get(f"{base}&min_edge=0.0").json()
    assert {row["prediction_id"] for row in out_zero} == {"pred-1", "pred-thin"}

    limited = client.get(f"{base}&min_edge=0.0&limit=1").json()
    assert len(limited) == 1


def test_signals_model_edge_path_and_bad_timestamp(tmp_path):
    repo = _repo(tmp_path)
    now = datetime.now(UTC).isoformat(timespec="seconds")
    # Fresh market consensus: model_edge ok, edge = raw 0.6 - market 0.5.
    _seed_prediction(
        repo,
        event_uid="e-fresh",
        raw_model_prob=0.6,
        market_prob=0.5,
        market_coverage=2,
        market_observed_at=now,
        odds_decimal=2.0,
    )
    # Unparseable market timestamp -> observed_dt None -> freshness unknown,
    # model_edge still reports ok (freshness_sec None branch).
    _seed_prediction(
        repo,
        prediction_id="pred-badts",
        event_uid="e-badts",
        raw_model_prob=0.7,
        market_prob=0.5,
        market_coverage=1,
        market_observed_at="garbage",
        odds_decimal=2.0,
    )
    # Stale market observation (year 2000) -> status stale, skipped.
    _seed_prediction(
        repo,
        prediction_id="pred-stale",
        event_uid="e-stale",
        raw_model_prob=0.9,
        market_prob=0.5,
        market_coverage=3,
        market_observed_at="2000-01-01T00:00:00+00:00",
        odds_decimal=2.0,
    )
    client = _client()
    response = client.get(f"/signals?db_path={tmp_path / 't.sqlite'}")

    out = response.json()
    by_event = {row["event"]: row for row in out}
    assert set(by_event) == {"e-fresh", "e-badts"}
    assert by_event["e-fresh"]["edge_pct"] == 10.0
    assert by_event["e-fresh"]["edge_status"] == "ok"
    assert by_event["e-fresh"]["market_coverage"] == 2
    assert by_event["e-badts"]["edge_pct"] == 20.0


def test_betting_training_endpoint_reports_gate(tmp_path):
    _repo(tmp_path)
    client = _client()

    response = client.get(f"/betting-training?db_path={tmp_path / 't.sqlite'}&holdout_days=60")

    assert response.status_code == 200
    data = response.json()
    assert data["gate"] == "NO_GO"
    assert "matched_matches_below_minimum" in data["gate_reasons"]


def test_betting_training_endpoint_rejects_holdout_out_of_range(tmp_path):
    _repo(tmp_path)
    client = _client()

    response = client.get(f"/betting-training?db_path={tmp_path / 't.sqlite'}&holdout_days=366")

    assert response.status_code == 422


def test_api_main_wires_uvicorn_and_db_path_env(tmp_path, monkeypatch):
    import betdash.app.api as api_module

    calls: list[dict[str, object]] = []
    fake_uvicorn = SimpleNamespace(run=lambda *a, **kw: calls.append(kw))
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setattr(
        sys, "argv", ["api", "--port", "8123", "--db-path", str(tmp_path / "x.sqlite")]
    )
    monkeypatch.delenv("DB_PATH", raising=False)

    api_module.main()

    assert calls == [{"host": "127.0.0.1", "port": 8123, "log_level": "info"}]
    import os

    assert os.environ["DB_PATH"] == str(tmp_path / "x.sqlite")
