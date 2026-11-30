from betdash.app.dashboard_helpers import snapshot_state_badges


def test_snapshot_state_badges_handles_missing_metadata():
    assert snapshot_state_badges(None) == ["нет данных", "версия неизвестна"]


def test_snapshot_state_badges_marks_stale_and_corrections():
    badges = snapshot_state_badges(1200, "v3", 2)
    assert badges == ["устарело", "версия v3", "правок: 2"]


def test_snapshot_state_badges_shows_model_version():
    badges = snapshot_state_badges(1200, "v3", 2, "m4")
    assert badges == ["устарело", "версия v3", "правок: 2", "модель m4"]
