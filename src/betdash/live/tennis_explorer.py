"""Recent tennis results from Tennis Explorer's public results pages.

Used as an additional recent-results source when ESPN does not cover a draw
(ITF/challenger events and smaller WTA tournaments).  No API key required.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.request import urlopen

from betdash.live.espn_results import RecentResult, store_results

logger = logging.getLogger(__name__)

BASE_URL = "https://www.tennisexplorer.com/matches/"
_TIMEOUT = 25
_TOURS = {"atp": "atp-single", "wta": "wta-single"}
_SEED_RE = re.compile(r"\s*\(\d+\)\s*$")


@dataclass(slots=True)
class _Row:
    row_id: str
    classes: str
    cells: list[tuple[str, str]]
    links: list[str]


class _MatchesParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[_Row] = []
        self._row: _Row | None = None
        self._cell: list[str] | None = None
        self._cell_class = ""
        self._row_links: list[str] = []
        self.tournament = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key: (value or "") for key, value in attrs}
        if tag == "tr":
            self._row = _Row(
                row_id=attributes.get("id", ""),
                classes=attributes.get("class", ""),
                cells=[],
                links=[],
            )
            self._row_links = []
        elif tag == "td" and self._row is not None:
            self._cell_class = attributes.get("class", "")
            self._cell = []
        elif tag == "a" and self._row is not None:
            href = attributes.get("href", "")
            if href:
                self._row_links.append(href)

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "td" and self._row is not None and self._cell is not None:
            self._row.cells.append((self._cell_class, "".join(self._cell).strip()))
            self._cell = None
            self._cell_class = ""
        elif tag == "tr" and self._row is not None:
            self._row.links = self._row_links
            classes = self._row.classes.split()
            if "head" in classes and self._row.cells:
                self.tournament = self._row.cells[0][1]
            if self._row.row_id or "head" in classes:
                self.rows.append(self._row)
            self._row = None

    # HTMLParser's handle_data is only called between start/end tags; the
    # current cell buffer is tracked separately from the row cell list.
    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)


def _clean_name(text: str) -> str:
    return _SEED_RE.sub("", str(text or "")).strip()


def _cell_text(row: _Row, cls: str) -> str:
    for cell_class, text in row.cells:
        if cls in cell_class.split():
            return text
    return ""


def _set_games(text: str) -> int | None:
    text = str(text or "").strip()
    if not text:
        return None
    match = re.match(r"(\d+)", text)
    if not match:
        return None
    value = match.group(1)
    # Tennis Explorer collapses "6 5" into "65" for a 6-5 tiebreak score.
    # Only a two-character score starting with a plausible game count (6/7)
    # is such a concatenation; "10"/"12" are super-tiebreak totals and must
    # stay two-digit.
    if len(value) == 2 and value[0] in "67":
        return int(value[0])
    return int(value)


def _score_rows(winner: _Row, loser: _Row) -> str:
    parts: list[str] = []
    wcells = [text for cls, text in winner.cells if "score" in cls.split()]
    lcells = [text for cls, text in loser.cells if "score" in cls.split()]
    for index in range(max(len(wcells), len(lcells))):
        w = _set_games(wcells[index]) if index < len(wcells) else None
        lg = _set_games(lcells[index]) if index < len(lcells) else None
        if w is None or lg is None:
            continue
        parts.append(f"{w}-{lg}")
    return " ".join(parts)


def _time_value(row: _Row) -> time | None:
    text = _cell_text(row, "time")
    match = re.match(r"(\d{1,2}):(\d{2})", text or "")
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None
    return time(hour=hour, minute=minute)


def _match_id(row: _Row) -> str:
    for link in row.links:
        match = re.search(r"/match-detail/\?id=(\d+)", link)
        if match:
            return match.group(1)
    return ""


def parse_matches_page(html: str, *, day: date, tour: str) -> list[RecentResult]:
    """Parse one Tennis Explorer day page into completed singles results."""
    parser = _MatchesParser()
    parser.feed(html)
    grouped: dict[str, list[_Row]] = {}
    order: list[str] = []
    for row in parser.rows:
        match = re.fullmatch(r"r(\d+)(b?)", row.row_id)
        if not match:
            continue
        base = match.group(1)
        if base not in grouped:
            grouped[base] = []
            order.append(base)
        grouped[base].append(row)

    out: list[RecentResult] = []
    for base in order:
        rows = grouped[base]
        if len(rows) != 2:
            continue
        main, second = rows
        main_name = _clean_name(_cell_text(main, "t-name"))
        second_name = _clean_name(_cell_text(second, "t-name"))
        if not main_name or not second_name:
            continue
        try:
            main_sets = int(_cell_text(main, "result") or 0)
            second_sets = int(_cell_text(second, "result") or 0)
        except ValueError:
            continue
        if main_sets == second_sets:
            winner, loser = main, second
        elif main_sets > second_sets:
            winner, loser = main, second
        else:
            winner, loser = second, main
        winner_name = _clean_name(_cell_text(winner, "t-name"))
        loser_name = _clean_name(_cell_text(loser, "t-name"))
        score = _score_rows(winner, loser)
        if not score:
            continue
        start_time = _time_value(main)
        start_at = datetime.combine(day, start_time or time(0, 0), tzinfo=timezone.utc)
        match_id = _match_id(main) or _match_id(second)
        event_uid = f"te:{match_id}" if match_id else f"te:{day.isoformat()}:{base}"
        out.append(
            RecentResult(
                event_uid=event_uid,
                start_at=start_at,
                league=parser.tournament or f"{tour.upper()} recent",
                participant_a=winner_name,
                participant_b=loser_name,
                score=score,
                source="te",
            )
        )
    return out


def fetch_day_results(day: date, tour: str) -> list[RecentResult]:
    type_name = _TOURS.get(tour)
    if type_name is None:
        return []
    url = f"{BASE_URL}?type={type_name}&year={day.year}&month={day.month}&day={day.day}"
    try:
        with urlopen(url, timeout=_TIMEOUT) as response:
            html = response.read().decode("utf-8", "replace")
        return parse_matches_page(html, day=day, tour=tour)
    except Exception as exc:
        logger.debug("tennis-explorer: fetch failed %s: %s", url, exc)
        return []


def fetch_recent_results(
    days: int = 60, tours: tuple[str, ...] = ("atp", "wta"), *, today: datetime | None = None
) -> list[RecentResult]:
    end = (today or datetime.now(timezone.utc)).astimezone(timezone.utc).date()
    by_uid: dict[str, RecentResult] = {}
    for tour in tours:
        for offset in range(max(1, int(days))):
            day = end - timedelta(days=offset)
            for row in fetch_day_results(day, tour):
                by_uid[row.event_uid] = row
    return sorted(by_uid.values(), key=lambda r: (r.start_at, r.event_uid))


def ingest_recent_results(
    repo: Any,
    days: int = 60,
    tours: tuple[str, ...] = ("atp", "wta"),
    *,
    today: datetime | None = None,
) -> dict[str, Any]:
    rows = fetch_recent_results(days=days, tours=tours, today=today)
    return store_results(repo, rows)
