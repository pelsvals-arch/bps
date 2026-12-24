"""Head-to-head summaries and modest probability adjustments.

The summary is built from Flashscore's public H2H payload (``sections`` with
``Last matches: <player>`` and ``Head-to-head matches`` entries).  The
adjustment is deliberately conservative: a few meetings move the model
probability only slightly, and no meetings leave it untouched.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

H2H_SHRINK_MATCHES = 5.0
H2H_MAX_WEIGHT = 0.15
H2H_WEIGHT_SCALE = 3.0


def _key(value: object) -> str:
    return str(value or "").strip().casefold()


def _mapping(value: object) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _name_of(entity: object) -> str:
    data = _mapping(entity)
    return _key(data.get("name")) if data is not None else ""


def _side_winner(match: Mapping[str, Any]) -> str | None:
    try:
        home = int(match.get("home_score"))  # type: ignore[arg-type]
        away = int(match.get("away_score"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if home == away:
        return None
    return "home" if home > away else "away"


@dataclass(frozen=True)
class H2HSummary:
    """Head-to-head record between two players plus their recent form."""

    player1: str = ""
    player2: str = ""
    matches: int = 0
    p1_wins: int = 0
    p2_wins: int = 0
    p1_form_wins: int = 0
    p1_form_matches: int = 0
    p2_form_wins: int = 0
    p2_form_matches: int = 0
    last_meeting: str | None = None

    @property
    def p1_win_rate(self) -> float | None:
        if self.matches <= 0:
            return None
        return self.p1_wins / self.matches

    @property
    def p1_shrunk_win_rate(self) -> float:
        """Win rate pulled toward 50% when there are only a few meetings."""
        return (self.p1_wins + H2H_SHRINK_MATCHES / 2) / (self.matches + H2H_SHRINK_MATCHES)

    def as_dict(self) -> dict[str, Any]:
        return {
            "player1": self.player1,
            "player2": self.player2,
            "matches": self.matches,
            "p1_wins": self.p1_wins,
            "p2_wins": self.p2_wins,
            "p1_win_rate": self.p1_win_rate,
            "p1_shrunk_win_rate": self.p1_shrunk_win_rate,
            "p1_form": {"wins": self.p1_form_wins, "matches": self.p1_form_matches},
            "p2_form": {"wins": self.p2_form_wins, "matches": self.p2_form_matches},
            "last_meeting": self.last_meeting,
        }


def h2h_summary_from_flashscore(
    payload: Mapping[str, Any],
    player1: str,
    player2: str,
    *,
    recent_limit: int = 10,
) -> H2HSummary:
    """Summarize meetings between two players and their recent form.

    ``player1``/``player2`` are the names as shown on the current match; the
    H2H sections are matched by name.  Duplicated feed sections are collapsed
    by match id.
    """
    p1_key, p2_key = _key(player1), _key(player2)
    meetings: dict[str, Mapping[str, Any]] = {}
    form: dict[str, dict[str, tuple[str, bool]]] = {p1_key: {}, p2_key: {}}
    sections = payload.get("sections")
    if not isinstance(sections, list):
        sections = []
    for raw_section in sections:
        section = _mapping(raw_section)
        if section is None:
            continue
        title = str(section.get("name") or "")
        matches = section.get("matches")
        if not isinstance(matches, list):
            continue
        if title.casefold().startswith("head-to-head"):
            for raw_match in matches:
                match = _mapping(raw_match)
                if match is None or match.get("id") is None:
                    continue
                meetings[str(match["id"])] = match
            continue
        if not title.casefold().startswith("last matches:"):
            continue
        player = _key(title.split(":", 1)[1])
        bucket = form.get(player)
        if bucket is None:
            continue
        for raw_match in matches:
            match = _mapping(raw_match)
            if match is None or match.get("id") is None:
                continue
            result = str(match.get("result") or "").casefold()
            if result not in {"win", "loss"}:
                continue
            when = str(match.get("start_time") or match.get("date") or "")
            bucket[str(match["id"])] = (when, result == "win")

    p1_wins = p2_wins = 0
    last_meeting: str | None = None
    for match in meetings.values():
        winner = _side_winner(match)
        if winner is None:
            continue
        winner_key = _name_of(match.get(winner))
        if winner_key == p1_key:
            p1_wins += 1
        elif winner_key == p2_key:
            p2_wins += 1
        else:
            continue
        when = str(match.get("start_time") or match.get("date") or "")
        if when and (last_meeting is None or when > last_meeting):
            last_meeting = when

    def recent(player: str) -> tuple[int, int]:
        entries = sorted(form.get(player, {}).values(), key=lambda item: item[0], reverse=True)
        entries = entries[:recent_limit]
        return sum(1 for _when, won in entries if won), len(entries)

    p1_form_wins, p1_form_matches = recent(p1_key)
    p2_form_wins, p2_form_matches = recent(p2_key)
    return H2HSummary(
        player1=player1,
        player2=player2,
        matches=p1_wins + p2_wins,
        p1_wins=p1_wins,
        p2_wins=p2_wins,
        p1_form_wins=p1_form_wins,
        p1_form_matches=p1_form_matches,
        p2_form_wins=p2_form_wins,
        p2_form_matches=p2_form_matches,
        last_meeting=last_meeting,
    )


def h2h_adjusted_probability(
    p_model: float,
    summary: H2HSummary,
    *,
    max_weight: float = H2H_MAX_WEIGHT,
) -> float:
    """Blend the model probability with the shrunk H2H win rate.

    With no meetings the model probability is returned unchanged.  The
    weight grows with the number of meetings but never exceeds ``max_weight``.
    """
    if summary.matches <= 0 or max_weight <= 0:
        return p_model
    weight = max_weight * summary.matches / (summary.matches + H2H_WEIGHT_SCALE)
    blended = (1.0 - weight) * p_model + weight * summary.p1_shrunk_win_rate
    return min(max(blended, 0.01), 0.99)
