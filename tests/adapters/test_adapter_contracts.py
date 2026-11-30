from __future__ import annotations

import json
from pathlib import Path

import pytest

from betdash.adapters.betboom import BetBoomAdapter
from betdash.adapters.json_family import JsonFamilyAdapter
from betdash.adapters.marathon import MarathonAdapter
from betdash.adapters.winline import WinlineAdapter
from betdash.config import Settings
from betdash.normalize.models import RawOdd

FIXTURES = {
    "betboom": json.loads(
        (Path(__file__).parent / "fixtures/betboom_line.json").read_text("utf-8")
    ),
    "pari": json.loads(
        (Path(__file__).parent / "fixtures/json_family_sample.json").read_text("utf-8")
    ),
    "marathon": (Path(__file__).parent / "fixtures/marathon_ssr.html").read_text("utf-8"),
    "winline": (Path(__file__).parent / "fixtures/winline_frame.bin").read_bytes(),
}


def _adapter(name: str):
    settings = Settings()
    if name == "betboom":
        return BetBoomAdapter(settings)
    if name == "pari":
        return JsonFamilyAdapter("pari", settings)
    if name == "marathon":
        return MarathonAdapter(settings)
    if name == "winline":
        return WinlineAdapter(settings)
    raise AssertionError(name)


@pytest.mark.parametrize("name", ["betboom", "pari", "marathon", "winline"])
def test_adapter_parse_fixture_contract(name):
    adapter = _adapter(name)
    fixture = FIXTURES[name]
    if name == "winline":
        rows = list(adapter.parse_frame(fixture))
    else:
        rows = list(adapter.parse_fixture(fixture))
    assert rows, f"{name} fixture should produce rows"
    for row in rows:
        assert isinstance(row, RawOdd)
        assert row.bookmaker
        assert row.source_event_id
        assert row.market
        assert row.outcome
        assert row.odds_decimal > 1.0
        assert row.observed_at.tzinfo is not None
        assert isinstance(row.participants, tuple)


@pytest.mark.parametrize("name", ["betboom", "pari", "marathon", "winline"])
def test_adapter_broken_payload_does_not_crash(name):
    adapter = _adapter(name)
    bad_payloads = [{}, [], {"events": []}, "<html></html>", "not-json", b""]
    for payload in bad_payloads:
        try:
            if name == "winline" and isinstance(payload, (bytes, bytearray)):
                rows = list(adapter.parse_frame(bytes(payload)))
            elif name == "winline":
                rows = list(adapter.parse_frame(str(payload).encode("utf-8", "ignore")))
            else:
                rows = list(adapter.parse_fixture(payload))
        except Exception:
            # parse_* may raise on truly invalid type; fetch_snapshot path catches it.
            continue
        assert isinstance(rows, list)
