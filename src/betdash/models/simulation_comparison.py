"""Compare ML backends by full match-simulation quality."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

from betdash.models.trainer_helpers import barnett_clarke_hold_rates
from betdash.tennis.blend import blend_score_distributions
from betdash.tennis.distribution import condition_distribution_on_win_prob
from betdash.tennis.dp import exact_score_distribution
from betdash.tennis.evaluation import SimulationMarketsAccumulator
from betdash.tennis.markets import ScoreAtom
from betdash.tennis.markov import markov_score_distribution, point_probability_from_hold

BackendOofRow = tuple[float, int, Mapping[str, Any]]
ELO_PER_RANK_UNIT = 15.0


def _safe_best_of(features: Mapping[str, Any]) -> int:
    try:
        value = int(features.get("best_of") or 3)
    except (TypeError, ValueError):
        value = 3
    return 5 if value == 5 else 3


def _empirical_target(row: Mapping[str, Any]) -> dict[str, Any]:
    features = row.get("features") or {}
    if not isinstance(features, Mapping):
        features = {}
    return {
        "surface": str(features.get("surface_name") or ""),
        "best_of": _safe_best_of(features),
        "tourney_level": "",
        "round": "",
        "elo_gap": (
            float(features.get("p1_elo_blend", 1500.0))
            - float(features.get("p2_elo_blend", 1500.0))
        )
        / ELO_PER_RANK_UNIT,
        "observed_at": str(row.get("event_start_at") or row.get("observed_at") or ""),
    }


def _row_key(row: Mapping[str, Any]) -> str:
    """Content-based key for a row, so the cache survives object churn."""
    try:
        return hashlib.sha256(
            json.dumps(row, sort_keys=True, default=str, separators=(",", ":")).encode()
        ).hexdigest()
    except Exception:
        return str(id(row))


def _base_distributions(
    row: Mapping[str, Any],
    repo: Any | None = None,
    blend_weight: float = 0.5,
    simulations: int = 2000,
    seed: int = 7,
    dist_cache: dict[tuple[Any, ...], dict[ScoreAtom, float]] | None = None,
) -> dict[str, dict[ScoreAtom, float]]:
    raw_features = row.get("features") or {}
    if not isinstance(raw_features, Mapping):
        raw_features = {}
    features: dict[str, Any] = dict(raw_features)
    best_of = _safe_best_of(features)
    try:
        p1_hold, p2_hold = barnett_clarke_hold_rates(features)
        p1_point = point_probability_from_hold(p1_hold)
        p2_point = point_probability_from_hold(p2_hold)
    except Exception:
        return {}

    distributions: dict[str, dict[ScoreAtom, float]] = {}
    sim_n = max(100, int(simulations))
    sim_seed = int(seed)
    markov_key = ("markov", round(p1_point, 6), round(p2_point, 6), best_of, sim_n, sim_seed)
    if dist_cache is not None and markov_key in dist_cache:
        distributions["markov"] = dist_cache[markov_key]
    else:
        try:
            markov_dist = markov_score_distribution(
                p1_point,
                p2_point,
                best_of=best_of,
                simulations=sim_n,
                seed=sim_seed,
            )
            distributions["markov"] = markov_dist
            if dist_cache is not None:
                dist_cache[markov_key] = markov_dist
        except Exception:
            pass
    if best_of == 3:
        exact_key = ("exact_dp", round(p1_point, 6), round(p2_point, 6), 3)
        if dist_cache is not None and exact_key in dist_cache:
            distributions["exact_dp"] = dist_cache[exact_key]
        else:
            try:
                exact_dist = exact_score_distribution(p1_point, p2_point, best_of=3)
                distributions["exact_dp"] = exact_dist
                if dist_cache is not None:
                    dist_cache[exact_key] = exact_dist
            except Exception:
                pass

    if repo is not None:
        p1 = str(row.get("p1") or "")
        p2 = str(row.get("p2") or "")
        if p1 and p2:
            target = _empirical_target(row)
            empirical_key = (
                "empirical",
                id(repo),
                p1,
                p2,
                tuple(sorted(target.items())),
            )
            empirical: dict[ScoreAtom, float] = {}
            if dist_cache is not None and empirical_key in dist_cache:
                empirical = dist_cache[empirical_key]
            else:
                try:
                    from betdash.tennis.empirical_provider import empirical_provider_distribution

                    empirical = empirical_provider_distribution(repo, p1, p2, target)
                except Exception:
                    empirical = {}
                if dist_cache is not None and empirical:
                    dist_cache[empirical_key] = empirical
            if empirical:
                distributions["empirical"] = empirical
                markov_base = distributions.get("markov")
                if markov_base:
                    bw = min(1.0, max(0.0, float(blend_weight)))
                    blend_key = ("blend", empirical_key, markov_key, bw)
                    if dist_cache is not None and blend_key in dist_cache:
                        distributions["blend"] = dist_cache[blend_key]
                    else:
                        blend_dist = blend_score_distributions(empirical, markov_base, bw)
                        distributions["blend"] = blend_dist
                        if dist_cache is not None:
                            dist_cache[blend_key] = blend_dist
    return distributions


def _conditioned_pairs(
    oof_rows: Sequence[BackendOofRow],
    base_by_row: Mapping[str, dict[str, dict[ScoreAtom, float]]],
) -> dict[str, list[dict[str, Any]]]:
    by_engine: dict[str, list[dict[str, Any]]] = {}
    for p1_prob, actual, row in oof_rows:
        base = base_by_row.get(_row_key(row)) or {}
        for engine, distribution in base.items():
            try:
                conditioned = condition_distribution_on_win_prob(distribution, float(p1_prob))
            except Exception:
                continue
            if not conditioned:
                continue
            by_engine.setdefault(engine, []).append(
                {
                    "distribution": conditioned,
                    "actual": int(actual),
                    "actual_score": row.get("actual_score") or row.get("score"),
                    "observed_at": row.get("event_start_at") or row.get("observed_at"),
                    "event_uid": row.get("event_uid"),
                }
            )
    return by_engine


def compare_backends_by_simulation(
    oof_by_backend: Mapping[str, Sequence[BackendOofRow]],
    repo: Any | None = None,
    blend_weight: float = 0.5,
    simulations: int = 2000,
    seed: int = 7,
) -> dict[str, dict[str, Any]]:
    """Return per-backend simulation metrics across score engines and markets.

    Rows are processed one at a time and each conditioned distribution is
    discarded after its losses are accumulated. Keeping every row's score
    distribution in memory grew peak RSS into gigabytes on the maintenance run.
    """
    seed_by_row: dict[str, int] = {}
    row_by_id: dict[str, Mapping[str, Any]] = {}
    entries_by_row: dict[str, list[tuple[str, float, int]]] = {}
    sample_counts: dict[str, int] = {}
    key_cache: dict[int, str] = {}
    row_index = 0
    for backend, rows in oof_by_backend.items():
        backend_name = str(backend)
        sample_counts[backend_name] = len(rows)
        for probability, actual, row in rows:
            row_id = key_cache.get(id(row))
            if row_id is None:
                row_id = _row_key(row)
                key_cache[id(row)] = row_id
            if row_id not in seed_by_row:
                seed_by_row[row_id] = int(seed) + row_index
                row_by_id[row_id] = row
            entries_by_row.setdefault(row_id, []).append(
                (backend_name, float(probability), int(actual))
            )
            row_index += 1

    accumulators: dict[str, dict[str, SimulationMarketsAccumulator]] = {
        backend_name: {} for backend_name in sample_counts
    }
    for row_id, row in row_by_id.items():
        base = _base_distributions(
            row,
            repo=repo,
            blend_weight=blend_weight,
            simulations=simulations,
            seed=seed_by_row[row_id],
        )
        if not base:
            continue
        for backend_name, probability, actual in entries_by_row[row_id]:
            engines = accumulators[backend_name]
            for engine, distribution in base.items():
                try:
                    conditioned = condition_distribution_on_win_prob(distribution, probability)
                except Exception:
                    continue
                if not conditioned:
                    continue
                accumulator = engines.get(engine)
                if accumulator is None:
                    accumulator = SimulationMarketsAccumulator()
                    engines[engine] = accumulator
                accumulator.add(
                    {
                        "distribution": conditioned,
                        "actual": actual,
                        "actual_score": row.get("actual_score") or row.get("score"),
                        "observed_at": row.get("event_start_at") or row.get("observed_at"),
                        "event_uid": row.get("event_uid"),
                    }
                )

    report: dict[str, dict[str, Any]] = {}
    for backend_name, engines in accumulators.items():
        report[backend_name] = {
            "samples": sample_counts[backend_name],
            "engines": {
                engine: accumulator.report() for engine, accumulator in sorted(engines.items())
            },
        }
    return report


def summarize_backend_simulation(
    report: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Pick best backend/engine per metric from a simulation comparison report."""
    metrics = {
        "winner_log_loss": ("winner", "log_loss"),
        "winner_brier": ("winner", "brier"),
        "score_log_loss": ("score", "log_loss"),
        "total_games_log_loss": ("markets", "total_games", "log_loss"),
        "total_sets_log_loss": ("markets", "total_sets", "log_loss"),
        "game_handicap_log_loss": ("markets", "game_handicap", "log_loss"),
        "set_handicap_log_loss": ("markets", "set_handicap", "log_loss"),
        "set1_game_handicap_log_loss": ("markets", "set1_game_handicap", "log_loss"),
        "set2_game_handicap_log_loss": ("markets", "set2_game_handicap", "log_loss"),
    }
    summary: dict[str, dict[str, Any]] = {}
    for metric, path in metrics.items():
        best: dict[str, Any] | None = None
        for backend, payload in report.items():
            engines = payload.get("engines") or {}
            if not isinstance(engines, Mapping):
                continue
            for engine, stats in engines.items():
                value: Any = stats
                parent: Any = None
                for key in path:
                    if not isinstance(value, Mapping):
                        value = None
                        parent = None
                        break
                    parent = value
                    value = value.get(key)
                try:
                    numeric = float(value)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(numeric):
                    continue
                if best is None or numeric < float(best["value"]):
                    samples = None
                    if isinstance(parent, Mapping):
                        raw_samples = parent.get("samples")
                        try:
                            samples = int(raw_samples) if raw_samples is not None else None
                        except (TypeError, ValueError):
                            samples = None
                    best = {
                        "backend": str(backend),
                        "engine": str(engine),
                        "value": numeric,
                        "samples": samples,
                    }
        if best is not None:
            summary[metric] = best
    return summary
