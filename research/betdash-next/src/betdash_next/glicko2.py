"""Glicko-2 period update primitives.

This module deliberately exposes a single-player period update rather than
silently choosing a period length or grouping matches. Callers must assemble
strictly prequential rating periods and pass only opponents' pre-period states.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable

_SCALE = 173.7178
_PI2 = math.pi * math.pi
_EPSILON = 1e-7


@dataclass(frozen=True)
class OpponentResult:
    rating: float
    deviation: float
    score: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.rating):
            raise ValueError("opponent rating must be finite")
        if not math.isfinite(self.deviation) or self.deviation <= 0:
            raise ValueError("opponent deviation must be positive and finite")
        if self.deviation > 350:
            raise ValueError("opponent deviation must not exceed 350")
        if not math.isfinite(self.score) or not 0 <= self.score <= 1:
            raise ValueError("score must be finite and between 0 and 1")


@dataclass(frozen=True)
class Glicko2Rating:
    rating: float = 1500.0
    deviation: float = 350.0
    volatility: float = 0.06

    def __post_init__(self) -> None:
        if not math.isfinite(self.rating):
            raise ValueError("rating must be finite")
        if not math.isfinite(self.deviation) or not 0 < self.deviation <= 350:
            raise ValueError("deviation must be in (0, 350]")
        if not math.isfinite(self.volatility) or not 0 < self.volatility <= 1:
            raise ValueError("volatility must be in (0, 1]")


def _g(phi: float) -> float:
    return 1.0 / math.sqrt(1.0 + 3.0 * phi * phi / _PI2)


def _expectation(mu: float, opponent_mu: float, opponent_phi: float) -> float:
    z = _g(opponent_phi) * (mu - opponent_mu)
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    exp_z = math.exp(z)
    return exp_z / (1.0 + exp_z)


def _new_volatility(phi: float, sigma: float, variance: float, delta: float, tau: float) -> float:
    a = math.log(sigma * sigma)
    delta_sq = delta * delta
    phi_sq = phi * phi

    def f(x: float) -> float:
        exp_x = math.exp(x)
        numerator = exp_x * (delta_sq - phi_sq - variance - exp_x)
        denominator = 2.0 * (phi_sq + variance + exp_x) ** 2
        return numerator / denominator - (x - a) / (tau * tau)

    A = a
    if delta_sq > phi_sq + variance:
        B = math.log(delta_sq - phi_sq - variance)
    else:
        k = 1
        while f(a - k * tau) < 0:
            k += 1
            if k > 1000:
                raise ArithmeticError("Glicko-2 volatility root could not be bracketed")
        B = a - k * tau

    f_a, f_b = f(A), f(B)
    for _ in range(100):
        C = A + (A - B) * f_a / (f_b - f_a)
        f_c = f(C)
        if abs(B - A) <= _EPSILON:
            return math.exp(A / 2.0)
        if f_c * f_b <= 0:
            A, f_a = B, f_b
        else:
            f_a /= 2.0
        B, f_b = C, f_c
    raise ArithmeticError("Glicko-2 volatility solver did not converge")


def update_rating(
    current: Glicko2Rating,
    results: Iterable[OpponentResult],
    *,
    tau: float = 0.5,
) -> Glicko2Rating:
    """Update one player's rating after a complete rating period.

    Empty periods increase uncertainty only. Every opponent value must be the
    rating/deviation snapshot from before this period; callers must not feed
    same-period updated values.
    """
    if not math.isfinite(tau) or not 0 < tau <= 1:
        raise ValueError("tau must be in (0, 1]")
    observations = tuple(results)
    mu = (current.rating - 1500.0) / _SCALE
    phi = current.deviation / _SCALE
    sigma = current.volatility

    if not observations:
        phi_star = math.sqrt(phi * phi + sigma * sigma)
        return Glicko2Rating(
            rating=current.rating,
            deviation=min(350.0, _SCALE * phi_star),
            volatility=sigma,
        )

    converted = [
        (
            (item.rating - 1500.0) / _SCALE,
            item.deviation / _SCALE,
            item.score,
        )
        for item in observations
    ]
    terms = []
    for opponent_mu, opponent_phi, score in converted:
        expected = _expectation(mu, opponent_mu, opponent_phi)
        weight = _g(opponent_phi)
        terms.append((weight, expected, score))

    information = sum(weight * weight * expected * (1.0 - expected)
                      for weight, expected, _ in terms)
    if information <= 0 or not math.isfinite(information):
        raise ArithmeticError("invalid Glicko-2 information")
    variance = 1.0 / information
    delta = variance * sum(weight * (score - expected)
                           for weight, expected, score in terms)
    sigma_prime = _new_volatility(phi, sigma, variance, delta, tau)
    phi_star = math.sqrt(phi * phi + sigma_prime * sigma_prime)
    phi_prime = 1.0 / math.sqrt(1.0 / (phi_star * phi_star) + 1.0 / variance)
    mu_prime = mu + phi_prime * phi_prime * sum(
        weight * (score - expected) for weight, expected, score in terms
    )

    result = Glicko2Rating(
        rating=1500.0 + _SCALE * mu_prime,
        deviation=min(350.0, _SCALE * phi_prime),
        volatility=sigma_prime,
    )
    if not all(math.isfinite(value) for value in (result.rating, result.deviation, result.volatility)):
        raise ArithmeticError("Glicko-2 update produced a non-finite result")
    return result
