from __future__ import annotations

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
