from __future__ import annotations

from datetime import datetime, timezone

from betdash.models.trainer import _event_has_junk_participants, _is_junk_participant
from betdash.normalize.models import CanonicalEvent


def test_is_junk_participant_detects_set_placeholders() -> None:
    assert _is_junk_participant("name:1 й сет")
    assert _is_junk_participant("name:2 й сет")
    assert _is_junk_participant("1-й сет")
    assert not _is_junk_participant("name:кравченко г")
    assert not _is_junk_participant("name:ринкон д")


def test_event_has_junk_participants() -> None:
    junk = CanonicalEvent(
        event_uid="e1",
        sport="tennis",
        league="x",
        participant_ids=["name:1 й сет", "name:2 й сет"],
        start_at=datetime.now(timezone.utc),
        mapping_confidence=1.0,
    )
    ok = CanonicalEvent(
        event_uid="e2",
        sport="tennis",
        league="x",
        participant_ids=["name:кравченко г", "name:ринкон д"],
        start_at=datetime.now(timezone.utc),
        mapping_confidence=1.0,
    )
    assert _event_has_junk_participants(junk) is True
    assert _event_has_junk_participants(ok) is False
