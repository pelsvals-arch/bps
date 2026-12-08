from __future__ import annotations

from betdash.tennis.markov import _number, _simulate_set, point_probability_from_serve


def test_number_rejects_non_numeric_values() -> None:
    assert _number("bad") == 0.0
    assert _number(None) == 0.0
    assert _number("1.5") == 1.5


def test_point_probability_without_data_is_neutral() -> None:
    assert point_probability_from_serve({}) == 0.5


class _ConstantRandom:
    def random(self) -> float:
        return 0.5


def test_simulate_set_stops_after_the_game_cap_without_tiebreak() -> None:
    # Each server always holds, so games alternate 1-0, 1-1, ... forever and
    # only the 100-game cap ends the set when the tiebreak is disabled.
    games = _simulate_set(_ConstantRandom(), 1.0, 1.0, 1, tiebreak=False)  # type: ignore[arg-type]
    assert games == (50, 50)
