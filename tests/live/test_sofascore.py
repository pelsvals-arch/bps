from __future__ import annotations

import io
import json
from types import SimpleNamespace
from unittest.mock import ANY

import pytest

from betdash.live.sofascore import _clear_live_cache, fetch_live_events, fetch_live_events_cached


@pytest.fixture(autouse=True)
def clear_live_cache():
    _clear_live_cache()
    yield
    _clear_live_cache()


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _opener(payload):
    def open_url(url, timeout=None):
        assert "api.sofascore.com" in url
        assert timeout == 5
        return _Response(json.dumps(payload).encode())

    return open_url


def _event(event_id, home, away, home_translation=None):
    team = {"name": home}
    if home_translation:
        team["fieldTranslations"] = {"nameTranslation": {"ru": home_translation}}
    return {
        "id": event_id,
        "startTimestamp": 1764253200,
        "homeTeam": team,
        "awayTeam": {"name": away},
        "homeScore": {"current": 1, "period1": 6, "period2": 0, "point": "0"},
        "awayScore": {"current": 2, "period1": 4, "period2": 0, "point": "15"},
        "status": {"description": "2nd set"},
        "tournament": {"name": "ATP Cup"},
        "category": {"slug": "tennis"},
    }


def test_fetch_live_events_parses_all_supported_sports():
    payload = {
        "events": [_event(1, "Djokovic", "Alcaraz", "Джокович"), _event(2, "Team A", "Team B")]
    }

    assert fetch_live_events("tennis", opener=_opener(payload)) == [
        {
            "event_id": 1,
            "start_at": "2025-11-27T14:20:00+00:00",
            "home": "Джокович",
            "away": "Alcaraz",
            "score": ANY,
            "market_states": ANY,
            "status": "2nd set",
            "tournament": "ATP Cup",
            "url": "https://www.sofascore.com/event/1",
            "source": "sofascore",
        },
        {
            "event_id": 2,
            "start_at": "2025-11-27T14:20:00+00:00",
            "home": "Team A",
            "away": "Team B",
            "score": ANY,
            "market_states": ANY,
            "status": "2nd set",
            "tournament": "ATP Cup",
            "url": "https://www.sofascore.com/event/2",
            "source": "sofascore",
        },
    ]


def test_live_score_describes_tennis_markets():
    rows = fetch_live_events(
        "tennis", opener=_opener({"events": [_event(3, "Sweeny", "Schoolkate")]})
    )
    row = rows[0]

    assert row["score"]["sets"] == {"home": 1, "away": 2}
    assert row["score"]["games"] == {"home": 0, "away": 0}
    assert row["score"]["points"] == {"home": "0", "away": "15"}
    assert row["score"]["current_set"] == 2
    assert row["score"]["completed_sets"][0]["score"] == "6:4"
    states = {state["market"]: state for state in row["market_states"]}
    assert states["match_winner"]["leader"] == "away"
    assert states["set_winner"]["state"] == "0:0"
    assert states["total_games"]["state"] == "сыграно 10"
    assert states["game_handicap"]["state"] == "0"


def test_live_score_handles_missing_score_fields():
    event = _event(4, "A", "B")
    event["homeScore"] = {}
    event["awayScore"] = {}
    event["status"] = {}

    row = fetch_live_events("tennis", opener=_opener({"events": [event]}))[0]

    assert row["score"]["sets"] == {"home": 0, "away": 0}
    assert row["score"]["games"] == {"home": 0, "away": 0}
    assert row["score"]["current_set"] == 1
    assert {state["market"] for state in row["market_states"]} == {
        "match_winner",
        "set_winner",
        "total_games",
        "game_handicap",
    }


def test_digitless_status_keeps_set_and_completed_sets_honest():
    event = _event(5, "A", "B")
    event["status"] = {"description": "Break"}
    event["homeScore"] = {"current": 1, "period1": 6}
    event["awayScore"] = {"current": 0, "period1": 4}

    row = fetch_live_events("tennis", opener=_opener({"events": [event]}))[0]

    assert row["score"]["current_set"] == 2
    assert row["score"]["completed_sets"] == [{"set": 1, "score": "6:4", "winner": "home"}]


def test_period_present_only_in_away_score_is_counted():
    event = _event(6, "A", "B")
    event["homeScore"] = {"current": 1, "period1": 6}
    event["awayScore"] = {"current": 0, "period1": 4, "period2": 3}

    row = fetch_live_events("tennis", opener=_opener({"events": [event]}))[0]

    assert row["score"]["games"] == {"home": 0, "away": 3}
    assert row["market_states"][2]["state"] == "сыграно 13"


def test_live_events_returns_empty_on_http_error():
    def broken(url, timeout=None):
        raise OSError("offline")

    assert fetch_live_events("tennis", opener=broken) == []


def test_live_events_tolerates_malformed_payload():
    def bad_json(url, timeout=None):
        return _Response(b"{not json")

    assert fetch_live_events("tennis", opener=bad_json) == []


def test_fetch_live_events_rejects_unknown_sport():
    assert fetch_live_events("hockey", opener=_opener({"events": []})) == []


def test_cached_live_events_reuses_fresh_response():
    calls = []

    def opener(url, timeout=None):
        calls.append(url)
        return _opener({"events": [_event(1, "Djokovic", "Alcaraz")]})(url, timeout)

    first = fetch_live_events_cached("tennis", opener=opener, now=lambda: 100)
    second = fetch_live_events_cached("tennis", opener=opener, now=lambda: 110)

    assert first == second
    assert len(calls) == 1


def test_cached_live_events_refetches_after_ttl():
    calls = []

    def opener(url, timeout=None):
        calls.append(url)
        return _opener({"events": [_event(1, "Djokovic", "Alcaraz")]})(url, timeout)

    fetch_live_events_cached("tennis", opener=opener, ttl_seconds=30, now=lambda: 100)
    fetch_live_events_cached("tennis", opener=opener, ttl_seconds=30, now=lambda: 200)

    assert len(calls) == 2


def test_cached_live_events_returns_last_good_rows_on_error():
    def broken(url, timeout=None):
        raise OSError("offline")

    good = fetch_live_events_cached(
        "tennis", opener=_opener({"events": [_event(7, "Rublev", "Zverev")]}), now=lambda: 100
    )
    fallback = fetch_live_events_cached("tennis", opener=broken, now=lambda: 200)

    assert [row["event_id"] for row in fallback] == [row["event_id"] for row in good]
    assert all(row["_stale"] for row in fallback)


def test_cached_live_events_marks_fresh_rows_not_stale():
    rows = fetch_live_events_cached(
        "tennis", opener=_opener({"events": [_event(8, "Sinner", "Fritz")]}), now=lambda: 100
    )
    assert all(row["_stale"] is False for row in rows)


def test_cached_live_events_stops_stale_fallback_after_max_age():
    def broken(url, timeout=None):
        raise OSError("offline")

    fetch_live_events_cached(
        "tennis", opener=_opener({"events": [_event(9, "Rublev", "Zverev")]}), now=lambda: 100
    )
    fallback = fetch_live_events_cached(
        "tennis",
        opener=broken,
        ttl_seconds=30,
        max_fallback_age_seconds=60,
        now=lambda: 500,
    )
    assert fallback == []


def test_cached_live_events_returns_copies():
    from betdash.live import sofascore

    fetch_live_events_cached(
        "tennis", opener=_opener({"events": [_event(10, "Sinner", "Fritz")]}), now=lambda: 100
    )
    first = fetch_live_events_cached("tennis", opener=broken_opener, now=lambda: 105)
    first[0]["home"] = "mutated"
    second = fetch_live_events_cached("tennis", opener=broken_opener, now=lambda: 106)
    assert second[0]["home"] == "Sinner"
    assert sofascore._LIVE_CACHE["tennis"][1][0]["home"] == "Sinner"


def broken_opener(url, timeout=None):
    raise OSError("offline")


def test_default_fetch_falls_back_to_curl(monkeypatch):
    import subprocess

    import betdash.live.sofascore as sofascore

    def blocked(url, timeout=None):
        raise OSError("403")

    def fake_run(args, **kwargs):
        assert args[0] == "curl"
        assert "events/live" in args[-1]
        payload = json.dumps({"events": [_event(11, "Sinner", "Fritz")]}).encode()
        return subprocess.CompletedProcess(args, 0, payload, b"")

    monkeypatch.setattr(sofascore, "urlopen", blocked, raising=False)
    fake_subprocess = SimpleNamespace(run=fake_run, PIPE=subprocess.PIPE)
    monkeypatch.setattr(sofascore, "subprocess", fake_subprocess, raising=False)

    rows = fetch_live_events("tennis", opener=None)
    assert [row["event_id"] for row in rows] == [11]


def test_custom_opener_failure_does_not_invoke_curl(monkeypatch):
    import subprocess

    import betdash.live.sofascore as sofascore

    monkeypatch.setattr(
        sofascore,
        "subprocess",
        SimpleNamespace(
            run=lambda *args, **kwargs: pytest.fail("curl must not be called"), PIPE=subprocess.PIPE
        ),
        raising=False,
    )

    assert fetch_live_events("tennis", opener=broken_opener) == []


def test_curl_failure_returns_empty(monkeypatch):
    import subprocess

    import betdash.live.sofascore as sofascore

    def blocked(url, timeout=None):
        raise OSError("403")

    def failed_run(args, **kwargs):
        return subprocess.CompletedProcess(args, 22, b"", b"curl failed")

    monkeypatch.setattr(sofascore, "urlopen", blocked, raising=False)
    fake_subprocess = SimpleNamespace(run=failed_run, PIPE=subprocess.PIPE)
    monkeypatch.setattr(sofascore, "subprocess", fake_subprocess, raising=False)

    assert fetch_live_events("tennis", opener=None) == []


def test_curl_timeout_returns_empty(monkeypatch):
    import subprocess

    import betdash.live.sofascore as sofascore

    def blocked(url, timeout=None):
        raise OSError("403")

    def timed_out_run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(sofascore, "urlopen", blocked, raising=False)
    fake_subprocess = SimpleNamespace(run=timed_out_run, PIPE=subprocess.PIPE)
    monkeypatch.setattr(sofascore, "subprocess", fake_subprocess, raising=False)

    assert fetch_live_events("tennis", opener=None) == []


def test_cached_live_events_uses_monotonic_clock_by_default():
    from pathlib import Path

    import betdash.live.sofascore as sofascore

    source = Path(sofascore.__file__).read_text(encoding="utf-8")
    assert "time.monotonic()" in source


def test_row_parses_digit_string_timestamp():
    event = _event(12, "A", "B")
    event["startTimestamp"] = " 1764253200 "

    row = fetch_live_events("tennis", opener=_opener({"events": [event]}))[0]

    assert row["start_at"] == "2025-11-27T14:20:00+00:00"


def test_now_value_coerces_supported_inputs(monkeypatch):
    import betdash.live.sofascore as sofascore

    monkeypatch.setattr(sofascore.time, "monotonic", lambda: 42.0)

    assert sofascore._now_value(None) == 42.0
    assert sofascore._now_value(lambda: 7) == 7.0
    assert sofascore._now_value(lambda: 1 / 0) == 42.0
    assert sofascore._now_value(lambda: "bad") == 42.0
    assert sofascore._now_value(lambda: []) == 42.0
    assert sofascore._now_value("12.5") == 12.5
    assert sofascore._now_value("bad") == 42.0
    assert sofascore._now_value(object()) == 42.0


def test_provider_fetch_live_delegates_to_cached_fetch(monkeypatch):
    import betdash.live.sofascore as sofascore

    monkeypatch.setattr(sofascore, "fetch_live_events_cached", lambda sport: [{"event_id": sport}])

    assert sofascore.SofaScoreLiveProvider().fetch_live("tennis") == [{"event_id": "tennis"}]
