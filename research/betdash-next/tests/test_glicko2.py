import pytest

from betdash_next.glicko2 import Glicko2Rating, OpponentResult, update_rating


def test_glicko2_published_example() -> None:
    result = update_rating(
        Glicko2Rating(1500.0, 200.0, 0.06),
        [
            OpponentResult(1400.0, 30.0, 1.0),
            OpponentResult(1550.0, 100.0, 0.0),
            OpponentResult(1700.0, 300.0, 0.0),
        ],
    )
    assert result.rating == pytest.approx(1464.06, abs=0.02)
    assert result.deviation == pytest.approx(151.52, abs=0.02)
    assert result.volatility == pytest.approx(0.059996, abs=0.000002)


def test_empty_period_preserves_rating_and_increases_deviation() -> None:
    # Start below the API's 350-point RD ceiling so the increase is observable.
    before = Glicko2Rating(1500.0, 200.0, 0.06)
    after = update_rating(before, [])
    assert after.rating == before.rating
    assert after.volatility == before.volatility
    assert after.deviation > before.deviation


@pytest.mark.parametrize(
    "kwargs",
    [
        {"rating": float("nan")},
        {"deviation": 0},
        {"deviation": 351},
        {"volatility": 0},
    ],
)
def test_invalid_rating_state_is_rejected(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        Glicko2Rating(**(Glicko2Rating().__dict__ | kwargs))


def test_invalid_opponent_result_is_rejected() -> None:
    with pytest.raises(ValueError):
        OpponentResult(1500, 100, 1.5)


def test_rating_period_uses_pre_period_opponent_snapshots() -> None:
    current = Glicko2Rating(1500, 200, 0.06)
    opponents = [
        OpponentResult(1400, 30, 1),
        OpponentResult(1550, 100, 0),
    ]
    first = update_rating(current, opponents)
    second = update_rating(current, opponents)
    assert first == second


def test_rating_period_is_invariant_to_observation_order() -> None:
    current = Glicko2Rating(1500, 200, 0.06)
    observations = [
        OpponentResult(1400, 30, 1),
        OpponentResult(1550, 100, 0),
        OpponentResult(1700, 300, 0),
    ]

    forward = update_rating(current, observations)
    reverse = update_rating(current, reversed(observations))

    assert reverse.rating == pytest.approx(forward.rating, abs=1e-10)
    assert reverse.deviation == pytest.approx(forward.deviation, abs=1e-10)
    assert reverse.volatility == pytest.approx(forward.volatility, abs=1e-10)
