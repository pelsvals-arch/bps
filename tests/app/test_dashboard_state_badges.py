from types import SimpleNamespace

from betdash.app.dashboard import StreamlitRuntime
from betdash.app.dashboard_helpers import snapshot_state_badges
from betdash.db.repository import AdapterHealth


def test_snapshot_state_badges_handles_missing_metadata():
    assert snapshot_state_badges(None) == ["нет данных", "версия неизвестна"]


def test_snapshot_state_badges_marks_stale_and_corrections():
    badges = snapshot_state_badges(1200, "v3", 2)
    assert badges == ["устарело", "версия v3", "правок: 2"]


def test_snapshot_state_badges_shows_model_version():
    badges = snapshot_state_badges(1200, "v3", 2, "m4")
    assert badges == ["устарело", "версия v3", "правок: 2", "модель m4"]


def test_snapshot_state_badges_marks_fresh_data_current():
    assert snapshot_state_badges(0, "v1") == ["актуально", "версия v1"]


def test_adapter_status_includes_corrections_and_model_version():
    health = AdapterHealth(
        bookmaker="B",
        status="ok",
        last_success=None,
        error_count=0,
        adapter_version="v3",
        last_error=None,
        rows_last_poll=1,
        payload_hash=None,
        freshness_sec=1200,
    )
    repo = SimpleNamespace(
        list_adapter_health=lambda: [health],
        correction_counts_by_bookmaker=lambda: {"B": 2},
    )
    runtime = StreamlitRuntime(
        repository=repo,
        trainer=SimpleNamespace(last_run_id=None, _state={"features_version": "m4"}),
        adapters=[object()],
        risk_engine=object(),
    )

    row = runtime.adapter_status()[0]
    assert row["correction_count"] == 2
    assert row["model_version"] == "m4"
