"""Blend empirical and Markov score distributions by OOF log loss."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, cast

from betdash.normalize.registry import normalize_name
from betdash.tennis.markets import ScoreAtom
from betdash.tennis.score import parse_tennis_score


def _mass(dist: Mapping[ScoreAtom, float]) -> float:
    return sum(max(0.0, float(v)) for v in dist.values())


def _p1_probability(dist: Mapping[ScoreAtom, float]) -> float:
    total = _mass(dist)
    if total <= 0:
        return 0.5
    p1 = 0.0
    for atom, probability in dist.items():
        left = sum(1 for a, b in atom if a > b)
        right = sum(1 for a, b in atom if b > a)
        if left > right:
            p1 += max(0.0, float(probability))
    return min(max(p1 / total, 1e-6), 1 - 1e-6)


def _actual_p1(actual: Any) -> float | None:
    if not isinstance(actual, (tuple, list)):
        return None
    if len(actual) == 2 and all(isinstance(x, (int, float)) for x in actual):
        return 1.0 if actual[0] > actual[1] else 0.0
    left = right = 0
    for pair in actual:
        try:
            a, b = pair
        except (TypeError, ValueError):
            return None
        if a > b:
            left += 1
        elif b > a:
            right += 1
    if left == right:
        return None
    return 1.0 if left > right else 0.0


def _log_loss(pairs: Sequence[Mapping[str, Any]], get_probability: Any) -> float:
    values: list[float] = []
    for pair in pairs:
        actual = _actual_p1(pair.get("actual"))
        if actual is None:
            continue
        p = min(max(float(get_probability(pair)), 1e-6), 1 - 1e-6)
        values.append(-(actual * math.log(p) + (1 - actual) * math.log(1 - p)))
    return sum(values) / len(values) if values else 0.0


def blend_score_distributions(
    empirical: Mapping[ScoreAtom, float],
    markov: Mapping[ScoreAtom, float],
    weight: float,
) -> dict[ScoreAtom, float]:
    """Create a normalized weighted mixture of two score distributions."""
    w = min(1.0, max(0.0, float(weight)))
    weights: dict[ScoreAtom, float] = {}
    for dist, factor in ((empirical, w), (markov, 1.0 - w)):
        for atom, probability in dist.items():
            weights[atom] = weights.get(atom, 0.0) + max(0.0, float(probability)) * factor
    total = sum(weights.values())
    if total <= 0:
        return {}
    return {atom: probability / total for atom, probability in weights.items()}


def _distribution_summary(distribution: Mapping[ScoreAtom, float]) -> tuple[float, float]:
    """Return (p1 mass, total mass) of a distribution with negatives clamped."""
    mass = 0.0
    p1_mass = 0.0
    for atom, probability in distribution.items():
        value = max(0.0, float(probability))
        mass += value
        left = sum(1 for a, b in atom if a > b)
        right = sum(1 for a, b in atom if b > a)
        if left > right:
            p1_mass += value
    return p1_mass, mass


BlendScore = tuple[float, float, float, float, float | None]


def _fit_blend_scores(scores: Sequence[BlendScore]) -> tuple[float, dict[str, float]]:
    """Choose the blend weight from precomputed (p1/total mass) summaries.

    A blended distribution's match-winner probability is an exact ratio of
    linear mixes of the two providers' masses, so no blended dictionaries are
    built for every candidate weight.
    """

    def _log_loss_value(p1_mass: float, mass: float, actual: float) -> float:
        p = _p1_probability_summary(p1_mass, mass)
        return -(actual * math.log(p) + (1.0 - actual) * math.log(1.0 - p))

    if not scores:
        return 0.5, {}

    def _summary_loss(p1_candidate: Any) -> tuple[float, int]:
        total = 0.0
        count = 0
        for e_p1, e_mass, m_p1, m_mass, actual in scores:
            if actual is None:
                continue
            p1_mass, mass = p1_candidate(e_p1, e_mass, m_p1, m_mass)
            total += _log_loss_value(p1_mass, mass, float(actual))
            count += 1
        return (total / count if count else 0.0), count

    empirical_loss, _ = _summary_loss(lambda ep, em, _mp, _mm: (ep, em))
    markov_loss, _ = _summary_loss(lambda _ep, _em, mp, mm: (mp, mm))
    losses = {"empirical": empirical_loss, "markov": markov_loss}
    best_weight, best_loss = 0.5, float("inf")
    for step in range(21):
        weight = step / 20.0
        loss, _ = _summary_loss(
            lambda ep, em, mp, mm, w=weight: (
                w * ep + (1.0 - w) * mp,
                w * em + (1.0 - w) * mm,
            )
        )
        if loss < best_loss:
            best_weight, best_loss = weight, loss
    losses["blend"] = best_loss
    return best_weight, losses


def _p1_probability_summary(p1_mass: float, mass: float) -> float:
    if mass <= 0:
        return 0.5
    return min(max(p1_mass / mass, 1e-6), 1 - 1e-6)


def fit_blend_weight(pairs: Sequence[Mapping[str, Any]]) -> tuple[float, dict[str, float]]:
    """Choose blend weight by match-winner log loss on OOF pairs."""
    if not pairs:
        return 0.5, {}
    scores: list[BlendScore] = []
    for pair in pairs:
        empirical = pair.get("empirical") or {}
        markov = pair.get("markov") or {}
        e_p1, e_mass = _distribution_summary(empirical)
        m_p1, m_mass = _distribution_summary(markov)
        scores.append((e_p1, e_mass, m_p1, m_mass, _actual_p1(pair.get("actual"))))
    return _fit_blend_scores(scores)


def fit_blend_weight_from_repository(repo: Any) -> tuple[float, dict[str, float]]:
    """Fit the score-blend weight from settled stored distributions.

    Only events that have a settled result are needed. Their uids are computed
    first, and score distributions are streamed one row at a time keeping only
    two scalar masses per provider, so a large table neither needs gigabytes
    of RAM nor decodes irrelevant rows.
    """
    events = {str(event.event_uid): event for event in repo.events_for_resolution()}
    settled: list[tuple[str, tuple[tuple[int, int], ...] | tuple[int, int]]] = []
    for result in repo.results():
        uid = str(result.get("event_uid"))
        actual = _actual_from_result(result, events.get(uid))
        if actual is not None:
            settled.append((uid, actual))
    known = {uid for uid, _actual in settled}
    # A settled match-winner label avoids comparing names across scripts
    # (bookmaker events are often Cyrillic, results are Latin).
    actuals_getter = getattr(repo, "linked_result_actuals", None)
    linked_actuals = actuals_getter() if callable(actuals_getter) else {}
    if isinstance(linked_actuals, Mapping):
        for uid, payload in linked_actuals.items():
            if uid in known or not isinstance(payload, Mapping):
                continue
            label = payload.get("actual")
            if label not in (0, 1):
                continue
            settled.append((str(uid), (1, 0) if label == 1 else (0, 1)))
            known.add(str(uid))
    linked_getter = getattr(repo, "linked_result_rows", None)
    linked_rows = linked_getter() if callable(linked_getter) else {}
    if isinstance(linked_rows, Mapping):
        for uid, result in linked_rows.items():
            if uid in known or not isinstance(result, Mapping):
                continue
            actual = _actual_from_result(result, events.get(str(uid)))
            if actual is None:
                continue
            settled.append((str(uid), actual))
            known.add(str(uid))
    if not settled:
        return 0.5, {}
    settled_uids = {uid for uid, _actual in settled}
    iterator = getattr(repo, "iter_score_distributions", None)
    rows: Iterable[Any]
    if callable(iterator):
        rows = cast(Iterable[Any], iterator(event_uids=list(settled_uids)))
    else:
        rows = cast(Iterable[Any], repo.score_distributions())
    by_event: dict[str, dict[str, dict[str, tuple[float, float]]]] = {}
    for row in rows:
        uid = str(row.get("event_uid"))
        if uid not in settled_uids:
            continue
        provider = str(row.get("provider"))
        if provider not in {"empirical", "markov"}:
            continue
        run_id = str(row.get("model_run_id"))
        bucket = by_event.setdefault(uid, {})
        entry = bucket.setdefault(run_id, {})
        # Rows stream newest first, so the first summary per provider is the
        # freshest one; older observations must not replace it.
        entry.setdefault(provider, _distribution_summary(row["distribution"]))
    scores: list[BlendScore] = []
    for uid, actual in settled:
        runs = by_event.get(uid)
        if not runs:
            continue
        actual_p1 = _actual_p1(actual)
        if actual_p1 is None:
            continue
        for summaries in runs.values():
            if not {"empirical", "markov"} <= summaries.keys():
                continue
            e_p1, e_mass = summaries["empirical"]
            m_p1, m_mass = summaries["markov"]
            scores.append((e_p1, e_mass, m_p1, m_mass, actual_p1))
    return _fit_blend_scores(scores)


def _actual_from_result(
    result: Mapping[str, Any], event: Any
) -> tuple[tuple[int, int], ...] | None:
    score = parse_tennis_score(str(result.get("score") or ""))
    if score is None or not score.sets:
        return None
    sets = tuple((int(a), int(b)) for a, b in score.sets)
    if event is None or not getattr(event, "participant_ids", None):
        return sets
    p1 = normalize_name(str(event.participant_ids[0]).split(":", 1)[-1])
    participant_a = normalize_name(str(result.get("participant_a") or ""))
    if p1 and participant_a and p1 != participant_a:
        return tuple((b, a) for a, b in sets)
    return sets
