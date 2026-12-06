from __future__ import annotations

from datetime import timezone

from betdash.live.espn_results import parse_scoreboard

PAYLOAD = {
    "events": [
        {
            "id": "801-2026",
            "name": "Open Angers",
            "groupings": [
                {
                    "grouping": {
                        "id": "2",
                        "slug": "womens-singles",
                        "displayName": "Women's Singles",
                    },
                    "competitions": [
                        {
                            "id": "186854",
                            "date": "2026-11-30T09:05Z",
                            "status": {"type": {"completed": True, "name": "STATUS_FINAL"}},
                            "notes": [
                                {
                                    "text": "Elena Pridankina (RUS) bt Valentina Ryser (SUI) 6-2 6-0",
                                    "type": "event",
                                }
                            ],
                            "competitors": [
                                {
                                    "id": "5725",
                                    "winner": False,
                                    "linescores": [{"value": 2}, {"value": 0}],
                                    "athlete": {"displayName": "Valentina Ryser"},
                                },
                                {
                                    "id": "14946",
                                    "winner": True,
                                    "linescores": [{"value": 6}, {"value": 6}],
                                    "athlete": {"displayName": "Elena Pridankina"},
                                },
                            ],
                        },
                        {
                            "id": "186907",
                            "date": "2026-11-30T15:05Z",
                            "status": {"type": {"completed": False, "name": "STATUS_SCHEDULED"}},
                            "competitors": [
                                {"id": "-4", "athlete": {"displayName": "TBD"}},
                                {"id": "-3", "athlete": {"displayName": "TBD"}},
                            ],
                        },
                    ],
                }
            ],
        }
    ]
}


def test_parse_scoreboard_returns_only_completed_singles_with_winner_first():
    rows = parse_scoreboard(PAYLOAD, tour="wta")

    assert len(rows) == 1
    row = rows[0]
    assert row.event_uid == "espn:186854"
    assert row.participant_a == "Elena Pridankina"
    assert row.participant_b == "Valentina Ryser"
    assert row.score == "6-2 6-0"
    assert row.start_at.tzinfo is not None
    assert row.start_at.astimezone(timezone.utc).hour == 9
