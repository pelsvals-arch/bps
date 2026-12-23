"""Honest accuracy and value evaluation for tennis score distributions."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from betdash.tennis.markets import ScoreAtom, market_probabilities
from betdash.tennis.score import parse_tennis_score

EvaluationPair = Mapping[str, Any]
_EPS = 1e-12


def _finite_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _clamp(value: float) -> float:
    return min(1.0 - _EPS, max(_EPS, value))


def _sort_key(pair: EvaluationPair) -> tuple[int, float | str]:
    text = str(pair.get("observed_at") or "")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return (1, text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (0, parsed.timestamp())


def _log_loss(probability: float, actual: int) -> float:
    p = _clamp(probability)
    return -(math.log(p) if actual == 1 else math.log(1.0 - p))


def _actual_atom(score_text: Any) -> ScoreAtom | None:
    score = parse_tennis_score(str(score_text or ""))
    if score is None or not score.sets:
        return None
    return tuple((int(a), int(b)) for a, b in score.sets)


def evaluation_report(pairs: Sequence[EvaluationPair]) -> dict[str, Any]:
    """Split result quality from betting value over chronological OOF pairs."""
    ordered = sorted(pairs, key=_sort_key)
    brier: list[float] = []
    log_losses: list[float] = []
    score_losses: list[float] = []
    evs: list[float] = []

    for pair in ordered:
        distribution = pair.get("distribution") or {}
        actual_value = _finite_float(pair.get("actual"))
        p1 = (
            market_probabilities(distribution, "match_winner").get("p1", 0.0)
            if distribution
            else 0.0
        )
        if distribution and actual_value is not None and 0.0 < p1 < 1.0:
            actual = 1 if actual_value >= 0.5 else 0
            brier.append((p1 - actual) ** 2)
            log_losses.append(_log_loss(p1, actual))

        atom = _actual_atom(pair.get("actual_score"))
        if atom is not None:
            score_probability = float(distribution.get(atom, 0.0))
            score_losses.append(-math.log(_clamp(score_probability)))

        market_p = _finite_float(pair.get("market_probability"))
        market_odds = _finite_float(pair.get("market_odds"))
        if (
            market_p is not None
            and market_odds is not None
            and 0.0 < p1 < 1.0
            and 0.0 < market_p < 1.0
            and market_odds > 1.0
        ):
            evs.append(p1 * market_odds - 1.0)

    observed = [str(pair["observed_at"]) for pair in ordered if pair.get("observed_at")]
    return {
        "oof_samples": len(ordered),
        "result_brier": sum(brier) / len(brier) if brier else None,
        "result_log_loss": sum(log_losses) / len(log_losses) if log_losses else None,
        "score_log_loss": sum(score_losses) / len(score_losses) if score_losses else None,
        "value_samples": len(evs),
        "value_ev": sum(evs) / len(evs) if evs else None,
        "first_observed_at": observed[0] if observed else None,
        "last_observed_at": observed[-1] if observed else None,
    }


def _actual_totals(atom: ScoreAtom) -> dict[str, int]:
    total_games = sum(a + b for a, b in atom)
    total_sets = len(atom)
    game_diff = sum(a - b for a, b in atom)
    set_diff = sum(1 for a, b in atom if a > b) - sum(1 for a, b in atom if b > a)
    return {
        "total_games": total_games,
        "total_sets": total_sets,
        "game_handicap": game_diff,
        "set_handicap": set_diff,
    }


def _distribution_value_mass(
    distribution: Mapping[ScoreAtom, float], market: str, value: int
) -> float:
    mass = 0.0
    for atom, probability in distribution.items():
        actual = _actual_totals(atom).get(market)
        if actual == value:
            mass += float(probability)
    return mass


def _set_game_diff(atom: ScoreAtom, set_index: int) -> int | None:
    if set_index < 0 or set_index >= len(atom):
        return None
    a, b = atom[set_index]
    return int(a) - int(b)


def _distribution_set_diff_mass(
    distribution: Mapping[ScoreAtom, float], set_index: int, value: int
) -> float:
    mass = 0.0
    for atom, probability in distribution.items():
        diff = _set_game_diff(atom, set_index)
        if diff == value:
            mass += float(probability)
    return mass


class SimulationMarketsAccumulator:
    """Stream one simulation pair at a time without keeping all distributions."""

    def __init__(self) -> None:
        self.samples = 0
        self._winner_brier: list[float] = []
        self._winner_log_loss: list[float] = []
        self._score_log_loss: list[float] = []
        self._market_log_loss: dict[str, list[float]] = {
            "total_games": [],
            "total_sets": [],
            "game_handicap": [],
            "set_handicap": [],
            "set1_game_handicap": [],
            "set2_game_handicap": [],
        }

    def add(self, pair: EvaluationPair) -> None:
        """Add one pair; keeps only scalar losses, not the distribution."""
        self.samples += 1
        distribution = pair.get("distribution") or {}
        if not distribution:
            return
        actual_value = _finite_float(pair.get("actual"))
        p1 = market_probabilities(distribution, "match_winner").get("p1", 0.0)
        if actual_value is not None and 0.0 < p1 < 1.0:
            actual = 1 if actual_value >= 0.5 else 0
            self._winner_brier.append((p1 - actual) ** 2)
            self._winner_log_loss.append(_log_loss(p1, actual))

        atom = _actual_atom(pair.get("actual_score"))
        if atom is None:
            return
        score_probability = float(distribution.get(atom, 0.0))
        self._score_log_loss.append(-math.log(_clamp(score_probability)))
        actuals = _actual_totals(atom)
        set_handicap_index = {"set1_game_handicap": 0, "set2_game_handicap": 1}
        for market, values in self._market_log_loss.items():
            set_index = set_handicap_index.get(market)
            if set_index is None:
                mass = _distribution_value_mass(distribution, market, actuals[market])
            else:
                diff = _set_game_diff(atom, set_index)
                if diff is None:
                    continue
                mass = _distribution_set_diff_mass(distribution, set_index, diff)
            values.append(-math.log(_clamp(mass)))

    def report(self) -> dict[str, Any]:
        """Return the same payload shape as ``simulation_markets_report``."""

        def _avg(values: list[float]) -> float | None:
            return sum(values) / len(values) if values else None

        return {
            "samples": self.samples,
            "winner": {
                "brier": _avg(self._winner_brier),
                "log_loss": _avg(self._winner_log_loss),
                "samples": len(self._winner_brier),
            },
            "score": {
                "log_loss": _avg(self._score_log_loss),
                "samples": len(self._score_log_loss),
            },
            "markets": {
                market: {"log_loss": _avg(values), "samples": len(values)}
                for market, values in self._market_log_loss.items()
            },
        }


def simulation_markets_report(pairs: Sequence[EvaluationPair]) -> dict[str, Any]:
    """Evaluate simulation quality across winner, score, total and handicap markets."""
    accumulator = SimulationMarketsAccumulator()
    for pair in sorted(pairs, key=_sort_key):
        accumulator.add(pair)
    return accumulator.report()


def segment_calibration_report(
    pairs: Sequence[EvaluationPair],
    segment_key: str,
    data_version: str | None = None,
    model_version: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Group OOF pairs by a segment and report quality with its denominator."""
    grouped: dict[str, list[EvaluationPair]] = {}
    for pair in pairs:
        segment = str(pair.get(segment_key, "неизвестно"))
        grouped.setdefault(segment, []).append(pair)

    report: dict[str, dict[str, Any]] = {}
    for segment, group in grouped.items():
        metrics = evaluation_report(group)
        metrics.update(
            denominator=len(group),
            data_version=data_version,
            model_version=model_version,
        )
        report[segment] = metrics
    return report


def line_market_report(
    pairs: Sequence[EvaluationPair],
    data_version: str | None = None,
    model_version: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Report model quality per market and line with an explicit denominator."""
    grouped: dict[str, list[EvaluationPair]] = {}
    for pair in pairs:
        key = f"{pair.get('market', 'match_winner')}:{pair.get('line')}"
        grouped.setdefault(key, []).append(pair)

    report: dict[str, dict[str, Any]] = {}
    for key, group in grouped.items():
        metrics = evaluation_report(group)
        market_briers: list[float] = []
        market_losses: list[float] = []
        model_cmp_losses: list[float] = []
        for pair in group:
            market_p = _finite_float(pair.get("market_probability"))
            actual_value = _finite_float(pair.get("actual"))
            distribution = pair.get("distribution") or {}
            if market_p is None or actual_value is None or not distribution:
                continue
            p1 = market_probabilities(distribution, "match_winner").get("p1", 0.0)
            if not (0.0 < p1 < 1.0):
                continue
            actual = 1 if actual_value >= 0.5 else 0
            clamped = _clamp(market_p)
            market_briers.append((clamped - actual) ** 2)
            market_losses.append(_log_loss(clamped, actual))
            model_cmp_losses.append(_log_loss(p1, actual))
        market_brier = sum(market_briers) / len(market_briers) if market_briers else None
        market_ll = sum(market_losses) / len(market_losses) if market_losses else None
        model_ll = sum(model_cmp_losses) / len(model_cmp_losses) if model_cmp_losses else None
        delta = market_ll - model_ll if market_ll is not None and model_ll is not None else None
        metrics.update(
            denominator=len(group),
            market_brier=market_brier,
            delta_log_loss=delta,
            data_version=data_version,
            model_version=model_version,
        )
        report[key] = metrics
    return report
