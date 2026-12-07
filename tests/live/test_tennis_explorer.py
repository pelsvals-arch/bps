from __future__ import annotations

from datetime import date

from betdash.live.tennis_explorer import _set_games, parse_matches_page

HTML = """
<table class="result">
<tr class="head flags"><td>Bogota challenger</td><td>S</td></tr>
<tr id="r10" class="one fRow bott">
  <td class="first time">22:25</td>
  <td class="t-name"><a href="/player/agamenone/">Agamenone F.</a> (7)</td>
  <td class="result">2</td><td class="score">6</td><td class="score">7</td>
  <td class="score"></td><td class="score"></td><td class="score"></td>
  <td><a href="/match-detail/?id=3393257">info</a></td>
</tr>
<tr id="r10b" class="one">
  <td class="t-name"><a href="/player/ganesan/">Ganesan A.</a></td>
  <td class="result">0</td><td class="score">1</td><td class="score">66</td>
  <td class="score"></td><td class="score"></td><td class="score"></td>
</tr>
<tr id="r11" class="two bott">
  <td class="first time">21:50</td>
  <td class="t-name"><a href="/player/rodriguez/">Rodriguez Rodriguez J.</a></td>
  <td class="result">1</td><td class="score">4</td><td class="score">7</td><td class="score">6</td>
  <td class="score"></td><td class="score"></td>
  <td><a href="/match-detail/?id=3391215">info</a></td>
</tr>
<tr id="r11b" class="two">
  <td class="t-name"><a href="/player/andrade/">Andrade Da Silva L.</a></td>
  <td class="result">2</td><td class="score">6</td><td class="score">65</td><td class="score">4</td>
  <td class="score"></td><td class="score"></td><td class="score"></td>
</tr>
</table>
"""


def test_parse_matches_page_pairs_winner_and_loser_rows():
    rows = parse_matches_page(HTML, day=date(2026, 12, 1), tour="atp")
    assert len(rows) == 2
    first = rows[0]
    assert first.event_uid == "te:3393257"
    assert first.participant_a == "Agamenone F."
    assert first.participant_b == "Ganesan A."
    assert first.score == "6-1 7-6"
    assert first.league == "Bogota challenger"
    assert first.source == "te"


def test_parse_matches_page_uses_winner_row_even_when_second_row_won_more_sets():
    rows = parse_matches_page(HTML, day=date(2026, 12, 1), tour="atp")
    second = rows[1]
    # The second row has 2 sets while the first has 1: the lower row is the winner.
    assert second.participant_a == "Andrade Da Silva L."
    assert second.participant_b == "Rodriguez Rodriguez J."
    assert second.score == "6-4 6-7 4-6"


def test_set_games_keeps_two_digit_tiebreak_totals():
    assert _set_games("10") == 10
    assert _set_games("12") == 12
    assert _set_games("1210") == 1210


def test_set_games_collapses_only_plausible_game_scores():
    assert _set_games("6") == 6
    assert _set_games("65") == 6
    assert _set_games("66") == 6
    assert _set_games("76") == 7


SUPER_TIEBREAK_HTML = """
<table class="result">
<tr id="r20" class="one">
  <td class="first time">20:00</td>
  <td class="t-name">Winner W.</td>
  <td class="result">2</td><td class="score">6</td><td class="score">10</td>
</tr>
<tr id="r20b" class="one">
  <td class="t-name">Loser L.</td>
  <td class="result">0</td><td class="score">4</td><td class="score">8</td>
</tr>
</table>
"""


def test_parse_matches_page_keeps_super_tiebreak_scores():
    rows = parse_matches_page(SUPER_TIEBREAK_HTML, day=date(2026, 12, 1), tour="atp")

    assert len(rows) == 1
    assert rows[0].score == "6-4 10-8"
