from __future__ import annotations

from datetime import datetime, timezone

from betdash.db.repository import Repository
from betdash.models import features as features_module
from betdash.normalize.models import CanonicalEvent


def test_build_features_can_skip_stale_sackmann_history(monkeypatch, tmp_path):
    def _must_not_run(*args, **kwargs):
        raise AssertionError("Sackmann features should be skipped")

    monkeypatch.setattr(features_module, "_tennis_sackmann_features", _must_not_run)
    repo = Repository(str(tmp_path / "features.db"))
    event = CanonicalEvent(
        event_uid="e1",
        sport="tennis",
        league="test",
        participant_ids=("name:Alice Smith", "name:Bob Jones"),
        start_at=datetime(2026, 12, 3, 12, tzinfo=timezone.utc),
        mapping_confidence=0.9,
    )

    result = features_module.build_features(event, repo, include_sackmann=False)

    assert result["p1_form"] == 0.5
    assert result["p2_form"] == 0.5
