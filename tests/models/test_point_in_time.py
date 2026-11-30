from __future__ import annotations

from datetime import datetime, timedelta, timezone

from betdash.db.repository import Repository
from betdash.models import trainer_helpers
from betdash.models.features import build_features
from betdash.normalize.models import CanonicalEvent
from betdash.results.ingest import ResultRow

T = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)


def test_walk_forward_windows_respect_embargo():
    rows = [
        {"event_start_at": T, "y": 0},
        {"event_start_at": T + timedelta(minutes=9), "y": 1},
        {"event_start_at": T + timedelta(minutes=10), "y": 0},
    ]
    windows = list(
        trainer_helpers.walk_forward_windows(
            rows,
            window=1,
            embargo=timedelta(minutes=5),
            row_time=lambda r: r["event_start_at"],
        )
    )
    second_train, second_test = windows[1]
    assert rows[0] in second_train
    assert rows[1] not in second_train
    assert second_test == [rows[2]]


def test_walk_forward_windows_skips_empty_train_folds():
    rows = [
        {"event_start_at": T + timedelta(minutes=minute), "y": minute}
        for minute in range(3)
    ]
    windows = list(
        trainer_helpers.walk_forward_windows(
            rows,
            window=1,
            embargo=timedelta(minutes=5),
            row_time=lambda r: r["event_start_at"],
        )
    )
    assert windows == []


def test_build_features_ignores_result_after_as_of(tmp_path):
    repo = Repository(str(tmp_path / "point_in_time.sqlite"))
    event = CanonicalEvent(
        event_uid="e1",
        sport="tennis",
        league="ATP",
        participant_ids=("p1", "p2"),
        start_at=T + timedelta(days=1),
        mapping_confidence=0.99,
    )
    repo.upsert_canonical_event(event)
    repo.save_result(
        "history",
        ResultRow(
            participant_a="p1",
            participant_b="p2",
            date="2026-01-10",
            score="2-0",
            league="ATP",
        ),
    )

    without_as_of = build_features(event, repo)
    with_as_of = build_features(event, repo, as_of=T)

    assert without_as_of["p1_rest_days"] == 1.0
    assert with_as_of["p1_rest_days"] == 30.0
