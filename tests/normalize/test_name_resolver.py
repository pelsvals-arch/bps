from __future__ import annotations

from datetime import datetime, timezone

from betdash.normalize.models import CanonicalEvent
from betdash.normalize.name_resolver import SackmannNameResolver, resolve_event_ids


def test_from_event_names_resolves_cyrillic_bookmaker_name_to_recent_player():
    resolver = SackmannNameResolver.from_event_names(
        ["Elena Pridankina", "Valentina Ryser", "Jessica Pegula", "Iva Jovic"]
    )

    resolved = resolver.resolve("пегула дж")

    assert resolved is not None
    assert resolved.canonical_name == "Jessica Pegula"


def test_resolve_event_ids_rewrites_bookmaker_participants():
    resolver = SackmannNameResolver.from_event_names(["Jessica Pegula", "Iva Jovic"])
    event = CanonicalEvent(
        event_uid="test",
        sport="tennis",
        league="test",
        participant_ids=("name:пегула дж", "name:йович ива"),
        start_at=datetime(2026, 12, 3, tzinfo=timezone.utc),
        mapping_confidence=0.9,
    )

    resolved = resolve_event_ids(event, resolver)

    assert resolved is not None
    assert set(resolved.participant_ids) == {"name:Jessica Pegula", "name:Iva Jovic"}
