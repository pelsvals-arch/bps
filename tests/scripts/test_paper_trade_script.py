from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "paper_trade.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("paper_trade_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeClient:
    def __init__(self, past: dict[str, Any] | None = None) -> None:
        self.past = past or {}
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def live_matches(self, sport: str = "tennis") -> dict[str, Any]:
        self.calls.append(("live_matches", (sport,)))
        return {}

    def matches(self, sport: str = "tennis", day_offset: int = 0) -> dict[str, Any]:
        self.calls.append(("matches", (sport, day_offset)))
        return self.past if day_offset else {}


def _finished_entry(match_id: str = "OLD1") -> dict[str, Any]:
    return {
        "id": match_id,
        "status": "finished",
        "home_score": 2,
        "away_score": 0,
        "periods": [
            {"name": "Set 1", "home": 6, "away": 4},
            {"name": "Set 2", "home": 6, "away": 4},
        ],
    }


def _open_signal(match_id: str = "OLD1") -> dict[str, Any]:
    return {
        "recorded_at": "2026-12-05T10:00:00+00:00",
        "match_id": match_id,
        "player1": "Alpha",
        "player2": "Bravo",
        "market": "match_winner",
        "line": None,
        "side": "home",
        "odds": 2.0,
        "model_probability": 0.6,
        "market_probability": 0.5,
        "edge": 0.2,
        "kelly_fraction": 0.1,
        "set_index": 0,
        "state": {"sets": [0, 0], "games": [0, 0], "points": [0, 0]},
        "status": "open",
        "settled_at": None,
        "final_score": None,
    }


def test_entries_can_scan_previous_days(tmp_path) -> None:
    script = _load_script()
    client = FakeClient({"competitions": [_finished_entry()]})
    entries = script._entries(client, days_back=2)
    assert "OLD1" in entries
    assert ("matches", ("tennis", 1)) in client.calls
    assert ("matches", ("tennis", 2)) in client.calls


def test_match_prior_ignores_implausible_overround() -> None:
    script = _load_script()
    stale = script.OddsQuote("Book", "match_winner", "FULL_TIME", None, 2.5, 2.5, True)
    sane = script.OddsQuote("Book", "match_winner", "FULL_TIME", None, 1.8, 2.2, True)
    prior, source = script._match_prior(None, [stale, sane])
    assert source == "market"
    assert prior == pytest.approx(0.55)
    assert script._match_prior(None, [stale]) == (None, "none")


def test_settle_finds_finished_match_from_previous_day(tmp_path, monkeypatch) -> None:
    script = _load_script()
    log = tmp_path / "signals.jsonl"
    log.write_text(json.dumps(_open_signal()) + "\n", encoding="utf-8")
    client = FakeClient({"competitions": [_finished_entry()]})
    monkeypatch.setattr(script, "_flashscore_client", lambda: client)
    script.settle(argparse.Namespace(log=str(log), days_back=2))
    records = script.load_signals(log)
    assert len(records) == 1
    assert records[0].status == "won"
    assert records[0].final_score == "2-0 6-4 6-4"
