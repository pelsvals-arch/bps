from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import betdash.live.tennis_explorer as te
from betdash.live.espn_results import RecentResult

EDGE_HTML = """
<table class="result">
<tr id="r30" class="one">
  <td class="t-name"><br/>Solo S.</td>
</tr>
<tr id="r31" class="one">
  <td class="t-name">Alpha A.</td><td class="result">2</td><td class="score">6</td>
</tr>
<tr id="r31b" class="one">
  <td class="t-name">   </td><td class="result">0</td><td class="score">4</td>
</tr>
<tr id="r32" class="one">
  <td class="t-name">Bravo B.</td><td class="result">x</td><td class="score">6</td>
</tr>
<tr id="r32b" class="one">
  <td class="t-name">Charlie C.</td><td class="result">0</td><td class="score">4</td>
</tr>
<tr id="r33" class="one">
  <td class="t-name">Delta D.</td><td class="result">1</td><td class="score">6</td>
</tr>
<tr id="r33b" class="one">
  <td class="t-name">Echo E.</td><td class="result">1</td><td class="score">4</td>
</tr>
<tr id="r34" class="one">
  <td class="time">25:00</td><td class="t-name">Foxtrot F.</td>
  <td class="result">1</td><td class="score">6</td>
</tr>
<tr id="r34b" class="one">
  <td class="t-name">Golf G.</td><td class="result">1</td><td class="score">4</td>
</tr>
<tr id="r35" class="one">
  <td class="t-name">Hotel H.</td><td class="result">1</td><td class="score"></td>
</tr>
<tr id="r35b" class="one">
  <td class="t-name">India I.</td><td class="result">1</td><td class="score"></td>
</tr>
</table>
"""

DAY_HTML = """
<table class="result">
<tr class="head flags"><td>Bogota challenger</td><td>S</td></tr>
<tr id="r40" class="one">
  <td class="time">09:30</td>
  <td class="t-name">Winner W.</td>
  <td class="result">2</td><td class="score">6</td>
  <td><a href="/match-detail/?id=777">info</a></td>
</tr>
<tr id="r40b" class="one">
  <td class="t-name">Loser L.</td>
  <td class="result">0</td><td class="score">4</td>
</tr>
</table>
"""


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False

    def read(self) -> bytes:
        return self.payload


def _result(uid: str, day: date, hour: int = 12) -> RecentResult:
    return RecentResult(
        event_uid=uid,
        start_at=datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc),
        league="ATP",
        participant_a="A",
        participant_b="B",
        score="6-4",
        source="te",
    )


def test_parse_matches_page_skips_malformed_and_incomplete_rows():
    rows = te.parse_matches_page(EDGE_HTML, day=date(2026, 12, 1), tour="atp")

    # Only the two well-formed pairs survive: r33 (equal sets, no time cell)
    # and r34 (invalid clock time), both won by their first row.
    assert [row.participant_a for row in rows] == ["Delta D.", "Foxtrot F."]
    assert [row.participant_b for row in rows] == ["Echo E.", "Golf G."]
    assert [row.score for row in rows] == ["6-4", "6-4"]
    assert all(row.start_at.time().isoformat() == "00:00:00" for row in rows)


def test_set_games_returns_none_for_non_numeric_text():
    assert te._set_games("-") is None
    assert te._set_games("ret.") is None


def test_fetch_day_results_returns_empty_for_unknown_tour(monkeypatch):
    calls: list[object] = []
    monkeypatch.setattr(te, "urlopen", lambda *args, **kwargs: calls.append(args))

    assert te.fetch_day_results(date(2026, 12, 8), "itf") == []
    assert calls == []


def test_fetch_day_results_builds_url_parses_page_and_closes(monkeypatch):
    seen: dict[str, object] = {}

    def fake_urlopen(url: str, timeout: int | None = None) -> _FakeResponse:
        seen["url"] = url
        seen["timeout"] = timeout
        return _FakeResponse(DAY_HTML.encode("utf-8"))

    monkeypatch.setattr(te, "urlopen", fake_urlopen)

    rows = te.fetch_day_results(date(2026, 12, 8), "wta")

    assert seen["url"] == (
        "https://www.tennisexplorer.com/matches/?type=wta-single&year=2026&month=12&day=8"
    )
    assert seen["timeout"] == te._TIMEOUT
    assert len(rows) == 1
    assert rows[0].event_uid == "te:777"
    assert rows[0].league == "Bogota challenger"
    assert rows[0].start_at.hour == 9
    assert rows[0].start_at.minute == 30


def test_fetch_day_results_swallows_network_errors(monkeypatch):
    def boom(*args: object, **kwargs: object) -> None:
        raise OSError("offline")

    monkeypatch.setattr(te, "urlopen", boom)

    assert te.fetch_day_results(date(2026, 12, 8), "atp") == []


def test_fetch_recent_results_dedupes_sorts_and_converts_today(monkeypatch):
    calls: list[tuple[date, str]] = []

    def fake_fetch(day: date, tour: str) -> list[RecentResult]:
        calls.append((day, tour))
        hour = 18 if tour == "wta" else 6
        return [
            _result(f"te:{tour}:{day.isoformat()}", day),
            _result("te:dup", day, hour),
        ]

    monkeypatch.setattr(te, "fetch_day_results", fake_fetch)
    # 01:00 at UTC+3 is still the previous day in UTC.
    today = datetime(2026, 12, 8, 1, 0, tzinfo=timezone(timedelta(hours=3)))

    rows = te.fetch_recent_results(days=2, tours=("atp", "wta"), today=today)

    assert calls == [
        (date(2026, 12, 7), "atp"),
        (date(2026, 12, 6), "atp"),
        (date(2026, 12, 7), "wta"),
        (date(2026, 12, 6), "wta"),
    ]
    assert len(rows) == 5
    assert [row.start_at for row in rows] == sorted(row.start_at for row in rows)
    duplicate = next(row for row in rows if row.event_uid == "te:dup")
    assert duplicate.start_at.hour == 18  # last fetch wins


def test_fetch_recent_results_clamps_days_to_at_least_one(monkeypatch):
    calls: list[tuple[date, str]] = []

    def fake_fetch(day: date, tour: str) -> list[RecentResult]:
        calls.append((day, tour))
        return []

    monkeypatch.setattr(te, "fetch_day_results", fake_fetch)

    assert (
        te.fetch_recent_results(
            days=0, tours=("atp",), today=datetime(2026, 12, 8, tzinfo=timezone.utc)
        )
        == []
    )
    assert calls == [(date(2026, 12, 8), "atp")]


def test_ingest_recent_results_passes_arguments_and_stores(monkeypatch):
    rows = [_result("te:1", date(2026, 12, 1))]
    seen: dict[str, object] = {}
    stored: dict[str, object] = {}

    def fake_fetch(**kwargs: object) -> list[RecentResult]:
        seen.update(kwargs)
        return rows

    def fake_store(repo: object, items: list[RecentResult]) -> dict[str, object]:
        stored["repo"] = repo
        stored["items"] = items
        return {"fetched": len(items), "stored": len(items), "duplicates": 0}

    monkeypatch.setattr(te, "fetch_recent_results", fake_fetch)
    monkeypatch.setattr(te, "store_results", fake_store)
    repo = object()
    today = datetime(2026, 12, 8, tzinfo=timezone.utc)

    report = te.ingest_recent_results(repo, days=3, tours=("atp",), today=today)

    assert seen == {"days": 3, "tours": ("atp",), "today": today}
    assert stored == {"repo": repo, "items": rows}
    assert report == {"fetched": 1, "stored": 1, "duplicates": 0}
