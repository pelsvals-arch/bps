from __future__ import annotations

import json
import sys
import types
from datetime import datetime, timezone

import pytest

from betdash import mcp_server
from betdash.config import Settings
from betdash.db.repository import AdapterHealth, Repository
from betdash.mcp_server import (
    build_server,
    events_payload,
    main,
    open_positions_payload,
    predictions_payload,
    report_payload,
    signals_payload,
)


def _settings(tmp_path) -> Settings:
    return Settings(db_path=str(tmp_path / "test.sqlite"), dashboard_workers_enabled=False)


def _seed(settings: Settings) -> Repository:
    repo = Repository(settings.db_path)
    repo.upsert_adapter_health(
        AdapterHealth(
            bookmaker="pari",
            status="ok",
            last_success=datetime(2026, 1, 1, tzinfo=timezone.utc),
            error_count=0,
            adapter_version="test/1",
        )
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
        rows = [
            # duplicate key: only the first row of a key is kept
            ("r1", "e1", "match_winner", "p1", 0.70, 0.70, 0.55, 3, now, 2.1, "[]"),
            ("r1", "e1", "match_winner", "p1", 0.70, 0.70, 0.55, 3, now, 2.1, "[]"),
            # legacy row without a raw model probability
            ("r1", "e1", "match_winner", "p2", 0.60, None, None, None, None, 2.5, "[]"),
            # unparseable market timestamp: freshness is unknown
            ("r1", "e1", "match_winner", "p3", 0.70, 0.70, 0.55, 3, "garbage", 2.1, "[]"),
            # invalid odds: skipped
            ("r1", "e1", "total_games", "over", 0.60, 0.60, 0.50, 3, now, 1.0, "[]"),
            # no market source: model_edge is not ok, so the row is skipped
            ("r1", "e1", "set_winner", "p1", 0.80, 0.80, 0.60, 0, now, 2.0, "[]"),
            # malformed reason payloads
            ("r1", "e2", "match_winner", "p1", 0.70, 0.70, 0.55, 3, now, 2.1, "not-json"),
            ("r1", "e2", "match_winner", "p2", 0.70, 0.70, 0.55, 3, now, 2.1, '["a", ""]'),
        ]
        for row in rows:
            conn.execute(
                """
                INSERT INTO predictions (model_run_id, event_uid, market, outcome, model_prob, raw_model_prob,
                                         market_prob, market_coverage, market_observed_at, odds_decimal, bookmaker,
                                         observed_at, event_start_at, created_at, reasons_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pari', ?, '2026-01-01T12:00:00+00:00', ?, ?)
                """,
                (*row[:10], now, now, row[10]),
            )
        conn.execute(
            """
            INSERT INTO bets (bet_id, prediction_id, event_uid, market, outcome, stake, odds_taken,
                              placed_at, settled_at, result, pnl)
            VALUES ('b1', 'p1', 'e1', 'match_winner', 'p1', 100, 2.0, '2026-01-01', NULL, NULL, NULL)
            """
        )
        conn.execute(
            """
            INSERT INTO bets (bet_id, prediction_id, event_uid, market, outcome, stake, odds_taken,
                              placed_at, settled_at, result, pnl)
            VALUES ('b2', 'p1', 'e1', 'match_winner', 'p1', 100, 2.0, '2026-01-01', '2026-01-02', 1, 100)
            """
        )
        conn.execute(
            """
            INSERT INTO bets (bet_id, prediction_id, event_uid, market, outcome, stake, odds_taken,
                              placed_at, settled_at, result, pnl)
            VALUES ('b3', 'p1', 'e1', 'match_winner', 'p1', 50, 2.0, '2026-01-01', '2026-01-02', 0, -50)
            """
        )
    return repo


def test_signal_and_prediction_payload_branches(tmp_path) -> None:
    settings = _settings(tmp_path)
    _seed(settings)

    signals = signals_payload(limit=10, min_edge=0.0, settings=settings)
    by_outcome = {(item["event"], item["outcome"]): item for item in signals}
    assert ("e1", "p2") in by_outcome
    assert by_outcome[("e1", "p2")]["edge_status"] == "legacy_implied"
    assert by_outcome[("e1", "p3")]["edge_status"] == "ok"
    assert by_outcome[("e1", "p3")]["freshness_sec"] is None
    assert ("e1", "p1") in by_outcome
    # The duplicate p1 row was deduped, the low-coverage and odds<=1 rows dropped.
    assert ("e1", "p1") in by_outcome
    assert len([item for item in signals if item["event"] == "e1" and item["outcome"] == "p1"]) == 1
    assert all(item["outcome"] != "over" for item in signals)
    assert all(item["market"] != "set_winner" for item in signals)

    limited = signals_payload(limit=1, min_edge=0.0, settings=settings)
    assert len(limited) == 1

    preds = predictions_payload(limit=10, model_run_id="r1", settings=settings)
    reasons = {(row["event_uid"], row["outcome"]): row["reasons"] for row in preds}
    assert reasons[("e2", "p1")] == []  # invalid JSON is dropped
    assert reasons[("e2", "p2")] == ["a"]  # blank entries are filtered


def test_events_payload_with_empty_query(tmp_path) -> None:
    settings = _settings(tmp_path)
    _seed(settings)
    assert events_payload("", settings=settings)[0]["event_uid"] == "e1"


def test_open_positions_and_report_payloads(tmp_path) -> None:
    settings = _settings(tmp_path)
    _seed(settings)

    positions = open_positions_payload(settings)
    assert [row["bet_id"] for row in positions] == ["b1"]

    report = report_payload(settings)
    assert report["count"] == 2
    assert report["wins"] == 1
    assert report["losses"] == 1
    assert report["pnl"] == pytest.approx(50.0)
    assert report["total_stake"] == pytest.approx(150.0)
    assert report["roi"] == pytest.approx(50.0 / 150.0)


def test_build_server_registers_tools_with_fake_fastmcp(tmp_path, monkeypatch) -> None:
    settings = _settings(tmp_path)
    _seed(settings)

    class FakeMCP:
        def __init__(self, name: str) -> None:
            self.name = name
            self.tools: dict[str, object] = {}

        def tool(self):
            def register(fn):
                self.tools[fn.__name__] = fn
                return fn

            return register

    fastmcp = types.ModuleType("mcp.server.fastmcp")
    fastmcp.FastMCP = FakeMCP  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mcp", types.ModuleType("mcp"))
    monkeypatch.setitem(sys.modules, "mcp.server", types.ModuleType("mcp.server"))
    monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", fastmcp)

    server = build_server(settings)
    assert server.name == "betdash"
    assert set(server.tools) == {
        "betdash_status",
        "betdash_adapter_health",
        "betdash_signals",
        "betdash_predictions",
        "betdash_latest_snapshots",
        "betdash_events",
        "betdash_open_positions",
        "betdash_report",
    }
    assert json.loads(server.tools["betdash_status"]())["db_exists"] is True
    assert json.loads(server.tools["betdash_adapter_health"]())[0]["bookmaker"] == "pari"
    assert json.loads(server.tools["betdash_signals"](limit=5, min_edge=0.0))
    assert json.loads(server.tools["betdash_predictions"](limit=5))
    assert json.loads(server.tools["betdash_latest_snapshots"](event_uid="e1")) == []
    assert json.loads(server.tools["betdash_events"](query="ATP"))
    assert json.loads(server.tools["betdash_open_positions"]())[0]["bet_id"] == "b1"
    assert json.loads(server.tools["betdash_report"]())["count"] == 2


def test_load_server_class_falls_back_to_mcp2(monkeypatch) -> None:
    import types

    monkeypatch.setitem(sys.modules, "mcp", types.ModuleType("mcp"))
    monkeypatch.setitem(sys.modules, "mcp.server", types.ModuleType("mcp.server"))
    monkeypatch.delitem(sys.modules, "mcp.server.fastmcp", raising=False)
    monkeypatch.delitem(sys.modules, "mcp.server.mcpserver", raising=False)

    class FakeMCPServer:
        pass

    mcp2 = types.ModuleType("mcp.server.mcpserver")
    mcp2.MCPServer = FakeMCPServer  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mcp.server.mcpserver", mcp2)

    assert mcp_server._load_server_class() is FakeMCPServer


def test_main_runs_the_server(monkeypatch) -> None:
    calls: list[bool] = []

    class FakeServer:
        def run(self) -> None:
            calls.append(True)

    monkeypatch.setattr(mcp_server, "build_server", lambda: FakeServer())
    main()
    assert calls == [True]
