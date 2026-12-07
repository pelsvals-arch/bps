from __future__ import annotations

import json
from datetime import datetime, timezone

from betdash.config import Settings
from betdash.db.repository import AdapterHealth, Repository, Snapshot
from betdash.mcp_server import (
    adapter_health_payload,
    build_server,
    events_payload,
    latest_snapshots_payload,
    predictions_payload,
    signals_payload,
    status_payload,
)


def _settings(tmp_path) -> Settings:
    return Settings(db_path=str(tmp_path / "test.sqlite"), dashboard_workers_enabled=False)


def test_read_only_payloads_expose_existing_db_data(tmp_path) -> None:
    settings = _settings(tmp_path)
    repo = Repository(settings.db_path)
    repo.upsert_adapter_health(
        AdapterHealth(
            bookmaker="pari",
            status="ok",
            last_success=datetime(2026, 1, 1, tzinfo=timezone.utc),
            error_count=0,
            adapter_version="test/1",
            rows_parsed=10,
            rows_dropped=0,
            parse_errors=0,
        )
    )
    repo.save_snapshots(
        [
            Snapshot(
                event_uid="e1",
                bookmaker="pari",
                market="match_winner",
                outcome="p1",
                odds_decimal=2.1,
                observed_at=datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc),
                source_event_id="s1",
                adapter_version="test/1",
            )
        ]
    )
    with repo.connection() as conn:
        conn.execute(
            """
            INSERT INTO canonical_events (event_uid, sport, league, participant_ids, start_at, mapping_confidence)
            VALUES ('e1', 'tennis', 'ATP', ?, '2026-01-01T12:00:00+00:00', 1.0)
            """,
            (json.dumps(["name:a", "name:b"]),),
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            INSERT INTO predictions (model_run_id, event_uid, market, outcome, line, model_prob, raw_model_prob,
                                     market_prob, market_coverage, market_observed_at, odds_decimal, bookmaker,
                                     observed_at, event_start_at, created_at, reasons_json)
            VALUES ('r1','e1','match_winner','p1',NULL,0.70,0.70,0.55,3,?,2.1,'pari',
                    ?, '2026-01-01T12:00:00+00:00', ?, '[]')
            """,
            (now, now, now),
        )

    status = status_payload(settings)
    assert status["db_exists"] is True
    assert status["snapshots"] == 1
    assert status["predictions"] == 1

    health = adapter_health_payload(settings)
    assert health[0]["bookmaker"] == "pari"
    assert health[0]["status"] == "ok"

    events = events_payload("ATP", settings=settings)
    assert events[0]["event_uid"] == "e1"

    snaps = latest_snapshots_payload("e1", settings=settings)
    assert snaps[0]["odds_decimal"] == 2.1

    preds = predictions_payload(limit=10, settings=settings)
    assert preds[0]["event_uid"] == "e1"

    signals = signals_payload(limit=10, min_edge=0.01, settings=settings)
    assert signals
    assert signals[0]["event"] == "e1"


def test_build_server_registers_expected_read_only_tools(tmp_path) -> None:
    settings = _settings(tmp_path)
    Repository(settings.db_path)  # init schema
    try:
        server = build_server(settings)
    except RuntimeError as exc:
        # Optional dependency may be absent in local env; payload tests still cover logic.
        assert "pip install -e '.[mcp]'" in str(exc)
        return

    tools = server._tool_manager._tools  # type: ignore[attr-defined]
    names = set(tools.keys())
    assert "betdash_status" in names
    assert "betdash_adapter_health" in names
    assert "betdash_signals" in names
    assert "betdash_predictions" in names
    assert "betdash_latest_snapshots" in names
    assert "betdash_events" in names
    assert "betdash_open_positions" in names
    assert "betdash_report" in names
    # No write/betting/execution tools.
    assert not any("place" in n or "settle_bet" == n or "collect" in n for n in names)
