#!/usr/bin/env python3
# ruff: noqa: E402
"""Train/evaluate on recent ESPN results and forecast today/tomorrow matches.

This intentionally avoids the stale Sackmann archive unless the caller asks
for it. It fetches completed current matches, builds features from the
canonical events/results tables, trains every available backend, and maps
bookmaker participants to the recent-player vocabulary before predicting.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from daily_forecast import (
    _is_real_match_event,
    _local_day_bounds,
    _market_prediction,
    _tomorrow_events,
)

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.live import espn_results, tennis_explorer
from betdash.models.baseline import EloRating, GlickoRating
from betdash.models.estimators import available_backends, fit_backend, predict_backend
from betdash.models.trainer import Trainer, _to_dt
from betdash.normalize.name_resolver import SackmannNameResolver, resolve_event_ids
from betdash.normalize.registry import normalize_name


def _numeric(features: dict[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for key, value in features.items():
        if isinstance(value, bool) or value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            out[key] = number
    return out


def _feature_names(rows: list[dict[str, float]]) -> list[str]:
    names: set[str] = set()
    for row in rows:
        names.update(row)
    return sorted(names)


def _vector(features: dict[str, float], names: list[str]) -> list[float]:
    return [float(features.get(name, 0.0)) for name in names]


def _recent_history(repo: Repository, player: str, limit: int = 5) -> dict[str, Any] | None:
    if not player:
        return None
    with repo.connection() as conn:
        rows = conn.execute(
            """
            SELECT event_date, league, participant_a, participant_b, score
            FROM results
            WHERE participant_a = ? OR participant_b = ?
            ORDER BY event_date DESC
            LIMIT ?
            """,
            (player, player, max(1, int(limit))),
        ).fetchall()
    if not rows:
        return None
    wins = losses = 0
    recent = []
    for row in rows:
        won = str(row["participant_a"]) == player
        wins += 1 if won else 0
        losses += 0 if won else 1
        recent.append(
            {
                "date": row["event_date"],
                "league": row["league"],
                "result": "W" if won else "L",
                "score": row["score"],
                "opponent": row["participant_b"] if won else row["participant_a"],
            }
        )
    return {"recent_wins": wins, "recent_losses": losses, "recent_matches": recent}


def _score_games(score: str, p1_is_winner: bool) -> tuple[int, int] | None:
    sets = re.findall(r"(\d+)-(\d+)", str(score or ""))
    if not sets:
        return None
    p1_games = sum(int(a) for a, _ in sets)
    p2_games = sum(int(b) for _, b in sets)
    if not p1_is_winner:
        p1_games, p2_games = p2_games, p1_games
    return p1_games, p2_games


def _player_view(history: dict[str, Any], player: str, when: datetime) -> dict[str, float]:
    recent = history.get(player)
    if not recent:
        return {
            "matches": 0.0,
            "wins_20": 0.5,
            "games_20": 0.5,
            "matches_14d": 0.0,
            "days_since": 60.0,
        }
    items = list(recent["recent"])
    wins = sum(1 for _d, won, _gw, _gl in items)
    games_won = sum(gw for _d, _w, gw, _gl in items)
    games_lost = sum(gl for _d, _w, _gw, gl in items)
    matches_14d = sum(1 for d, _w, _gw, _gl in items if (when.date() - d).days < 14)
    last = recent.get("last")
    days_since = 60.0 if last is None else min(60.0, max(0.0, float((when.date() - last).days)))
    return {
        "matches": float(len(items)),
        "wins_20": (wins + 1.0) / (len(items) + 2.0),
        "games_20": (games_won + 1.0) / (games_won + games_lost + 2.0),
        "matches_14d": float(matches_14d),
        "days_since": days_since,
    }


def _fast_features(
    p1: str,
    p2: str,
    history: dict[str, Any],
    h2h: dict[tuple[str, str], list[int]],
    elo: dict[str, EloRating],
    glicko: dict[str, GlickoRating],
    when: datetime,
    league: str,
) -> dict[str, float]:
    a = _player_view(history, p1, when)
    b = _player_view(history, p2, when)
    pair = tuple(sorted((p1, p2)))
    rec = h2h.get(pair, [0, 0])
    p1_h2h = rec[0] if pair and pair[0] == p1 else rec[1]
    p2_h2h = rec[1] if pair and pair[0] == p1 else rec[0]
    total_h2h = p1_h2h + p2_h2h
    text = league.lower()
    er = elo.setdefault("tennis", EloRating())
    gr = glicko.setdefault("tennis", GlickoRating())
    return {
        "elo_p1": float(er.probability(p1, p2)),
        "glicko_p1": float(gr.probability(p1, p2)),
        "p1_matches": a["matches"],
        "p2_matches": b["matches"],
        "p1_wins_20": a["wins_20"],
        "p2_wins_20": b["wins_20"],
        "p1_games_20": a["games_20"],
        "p2_games_20": b["games_20"],
        "p1_matches_14d": a["matches_14d"],
        "p2_matches_14d": b["matches_14d"],
        "p1_days_since": a["days_since"],
        "p2_days_since": b["days_since"],
        "win_rate_diff": a["wins_20"] - b["wins_20"],
        "game_rate_diff": a["games_20"] - b["games_20"],
        "rest_diff": a["days_since"] - b["days_since"],
        "h2h_p1": float(p1_h2h),
        "h2h_p2": float(p2_h2h),
        "h2h_rate": (p1_h2h + 0.5) / (total_h2h + 1.0),
        "is_wta": 1.0 if ("wta" in text or "women" in text or "жен" in text) else 0.0,
        "is_itf": 1.0 if ("itf" in text or "lower level" in text or "challenger" in text) else 0.0,
    }


def build_training_rows(
    repo: Repository, max_rows: int = 8000
) -> tuple[
    list[dict[str, Any]],
    dict[str, EloRating],
    dict[str, GlickoRating],
    dict[str, Any],
    dict[tuple[str, str], list[int]],
]:
    results = list(repo.results())
    results_by_uid = {str(r.get("event_uid")): r for r in results}
    events = [e for e in repo.events_for_resolution() if str(e.event_uid) in results_by_uid]
    events.sort(key=lambda e: _to_dt(e.start_at) or datetime.max.replace(tzinfo=UTC))

    candidates: list[tuple[Any, int, datetime, str, str]] = []
    seen_pairs: set[tuple[str, str, str]] = set()
    for event in events:
        result = results_by_uid.get(str(event.event_uid))
        if result is None:
            continue
        actual = Trainer._actual_for_event(event, result)
        if actual is None:
            continue
        start_at = _to_dt(event.start_at)
        if start_at is None:
            continue
        p1 = str(event.participant_ids[0]) if len(event.participant_ids) > 0 else ""
        p2 = str(event.participant_ids[1]) if len(event.participant_ids) > 1 else ""
        pair_key = (
            start_at.date().isoformat(),
            normalize_name(p1.removeprefix("name:")),
            normalize_name(p2.removeprefix("name:")),
        )
        pair_key = (pair_key[0], *sorted(pair_key[1:]))
        if pair_key in seen_pairs:
            continue
        seen_pairs.add(pair_key)
        candidates.append((event, int(actual), start_at, p1, p2))

    feature_from = max(0, len(candidates) - max(1, int(max_rows)))
    elo: dict[str, EloRating] = {}
    glicko: dict[str, GlickoRating] = {}
    history: dict[str, Any] = {}
    h2h: dict[tuple[str, str], list[int]] = {}
    rows: list[dict[str, Any]] = []
    for index, (event, actual, start_at, p1, p2) in enumerate(candidates):
        sport = str(event.sport or "tennis")
        er = elo.setdefault(sport, EloRating())
        gr = glicko.setdefault(sport, GlickoRating())
        if index >= feature_from:
            feats = _fast_features(
                p1, p2, history, h2h, elo, glicko, start_at, str(event.league or "")
            )
            feats["elo_p1"] = float(er.probability(p1, p2)) if p1 and p2 else 0.5
            feats["glicko_p1"] = float(gr.probability(p1, p2)) if p1 and p2 else 0.5
            rows.append(
                {
                    "event_uid": str(event.event_uid),
                    "event_start_at": start_at.isoformat(),
                    "features": feats,
                    "actual": int(actual),
                }
            )
        games = _score_games(
            str(results_by_uid[str(event.event_uid)].get("score", "")), actual == 1
        )
        if games is None:
            games = (0, 0)
        for player, won, gw, gl in (
            (p1, actual == 1, games[0], games[1]),
            (p2, actual == 0, games[1], games[0]),
        ):
            state = history.setdefault(player, {"recent": deque(maxlen=20), "last": None})
            state["recent"].append((start_at.date(), won, gw, gl))
            state["last"] = start_at.date()
        pair = tuple(sorted((p1, p2)))
        rec = h2h.setdefault(pair, [0, 0])
        if pair and pair[0] == p1:
            rec[0] += 1 if actual == 1 else 0
            rec[1] += 1 if actual == 0 else 0
        else:
            rec[1] += 1 if actual == 1 else 0
            rec[0] += 1 if actual == 0 else 0
        er.update(p1, p2, score_a=float(actual))
        gr.update(p1, p2, score_a=float(actual))
        if index and index % 5000 == 0:
            print(
                f"elo processed {index}/{len(candidates)}, rows={len(rows)}",
                file=sys.stderr,
                flush=True,
            )
    return rows, elo, glicko, history, h2h


def _is_singles_event(event: Any) -> bool:
    if not _is_real_match_event(event):
        return False
    league = str(getattr(event, "league", "")).lower()
    doubles_markers = ("пары", "парный", "doubles", "mixed", "микст", "team", "команды")
    return not any(marker in league for marker in doubles_markers)


def _fit_models(
    rows: list[dict[str, Any]], backends: list[str], jobs: int
) -> tuple[dict[str, Any], list[str], dict[str, str]]:
    feature_names = _feature_names([row["features"] for row in rows])
    X = [_vector(row["features"], feature_names) for row in rows]
    y = [int(row["actual"]) for row in rows]
    models: dict[str, Any] = {}
    errors: dict[str, str] = {}

    def _fit(backend: str) -> tuple[str, Any]:
        return backend, fit_backend(backend, X, y)

    if jobs <= 1 or len(backends) <= 1:
        for backend in backends:
            try:
                _, model = _fit(backend)
                models[backend] = model
            except Exception as exc:
                errors[backend] = f"{type(exc).__name__}: {exc}"
    else:
        with ThreadPoolExecutor(max_workers=min(jobs, len(backends))) as pool:
            futures = {pool.submit(_fit, backend): backend for backend in backends}
            for future in as_completed(futures):
                backend = futures[future]
                try:
                    _, model = future.result()
                    models[backend] = model
                except Exception as exc:
                    errors[backend] = f"{type(exc).__name__}: {exc}"
    return models, feature_names, errors


def _evaluate_backends(
    rows: list[dict[str, Any]], backends: list[str], jobs: int
) -> dict[str, dict[str, float | int | str]]:
    if len(rows) < 50:
        return {}
    split = max(1, int(len(rows) * 0.8))
    train, test = rows[:split], rows[split:]
    feature_names = _feature_names([row["features"] for row in train])
    X_train = [_vector(row["features"], feature_names) for row in train]
    y_train = [int(row["actual"]) for row in train]
    X_test = [_vector(row["features"], feature_names) for row in test]
    y_test = [int(row["actual"]) for row in test]

    def _one(backend: str) -> tuple[str, dict[str, float | int | str]]:
        try:
            model = fit_backend(backend, X_train, y_train)
            probs = [
                min(max(float(predict_backend(model, vector)), 1e-9), 1 - 1e-9) for vector in X_test
            ]
            correct = sum(1 for p, y in zip(probs, y_test, strict=False) if (p >= 0.5) == bool(y))
            brier = sum((p - y) ** 2 for p, y in zip(probs, y_test, strict=False)) / len(y_test)
            logloss = -sum(
                y * math.log(p) + (1 - y) * math.log(1 - p)
                for p, y in zip(probs, y_test, strict=False)
            ) / len(y_test)
            return backend, {
                "train": len(train),
                "test": len(test),
                "accuracy": correct / len(y_test),
                "brier": brier,
                "log_loss": logloss,
            }
        except Exception as exc:
            return backend, {"error": f"{type(exc).__name__}: {exc}"}

    out: dict[str, dict[str, float | int | str]] = {}
    if jobs <= 1 or len(backends) <= 1:
        for backend in backends:
            name, result = _one(backend)
            out[name] = result
    else:
        with ThreadPoolExecutor(max_workers=min(jobs, len(backends))) as pool:
            for name, result in pool.map(_one, backends):
                out[name] = result
    return out


def _predict_event(
    event: Any,
    resolver: SackmannNameResolver | None,
    models: dict[str, Any],
    feature_names: list[str],
    elo: dict[str, EloRating],
    glicko: dict[str, GlickoRating],
    history: dict[str, Any],
    h2h: dict[tuple[str, str], list[int]],
    repo: Repository,
    now: datetime,
) -> dict[str, Any]:
    market = _market_prediction(event, repo)
    out: dict[str, Any] = {
        "event_uid": str(event.event_uid),
        "start_at": str(getattr(event, "start_at", "")),
        "league": str(getattr(event, "league", "")),
        "p1": str(event.participant_ids[0]) if len(event.participant_ids) > 0 else None,
        "p2": str(event.participant_ids[1]) if len(event.participant_ids) > 1 else None,
        "models": {"market": market},
    }
    resolved = resolve_event_ids(event, resolver) if resolver else None
    if resolved is None:
        out["mapping_error"] = "participants_not_matched_to_recent_results"
        for backend in models:
            out["models"][backend] = {
                **market,
                "fallback": "market",
                "reason": out["mapping_error"],
            }
        return out
    p1, p2 = resolved.participant_ids
    feats = _fast_features(
        p1, p2, history, h2h, elo, glicko, now, str(getattr(event, "league", ""))
    )
    vector = _vector(_numeric(feats), feature_names)
    out["resolved_p1"] = p1
    out["resolved_p2"] = p2
    out["p1_history"] = _recent_history(repo, p1.removeprefix("name:"))
    out["p2_history"] = _recent_history(repo, p2.removeprefix("name:"))
    for backend, model in models.items():
        try:
            p1p = float(predict_backend(model, vector))
            p1p = min(max(p1p, 1e-6), 1 - 1e-6)
            out["models"][backend] = {"p1": p1p, "p2": 1.0 - p1p}
        except Exception as exc:
            out["models"][backend] = {
                **market,
                "fallback": "market",
                "error": f"{type(exc).__name__}: {exc}",
            }
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=None)
    parser.add_argument("--days", type=int, default=60, help="Recent ESPN result window")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--no-refresh", action="store_true", help="Do not fetch new ESPN results")
    parser.add_argument(
        "--max-train-rows",
        type=int,
        default=8000,
        help="Build feature rows for the most recent N results (Elo still spans full history)",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    settings = Settings()
    repo = Repository(args.db or settings.db_path)
    ingest_report: dict[str, Any] = {"skipped": True}
    if not args.no_refresh:
        espn = espn_results.ingest_recent_results(repo, days=args.days)
        te = tennis_explorer.ingest_recent_results(repo, days=args.days)
        ingest_report = {"espn": espn, "tennis_explorer": te}

    rows, elo, glicko, history, h2h = build_training_rows(repo, max_rows=args.max_train_rows)
    backends = [b for b in available_backends() if settings.enable_tabpfn or b != "tabpfn"]
    evaluation = _evaluate_backends(rows, backends, args.jobs)
    models, feature_names, fit_errors = _fit_models(rows, backends, args.jobs)

    day_start, day_end, now = _local_day_bounds(1)
    events = [e for e in _tomorrow_events(repo, day_start, day_end) if _is_singles_event(e)]
    resolver = SackmannNameResolver.from_recent_events(repo.path)
    predictions = [
        _predict_event(e, resolver, models, feature_names, elo, glicko, history, h2h, repo, now)
        for e in events
    ]

    payload = {
        "generated_at": now.isoformat(),
        "date": day_start.date().isoformat(),
        "ingest": ingest_report,
        "training_rows": len(rows),
        "training_source": "recent_results",
        "backends": backends,
        "evaluation": evaluation,
        "fit_errors": fit_errors,
        "matches": len(predictions),
        "events": predictions,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        mapped = sum(1 for e in predictions if "mapping_error" not in e)
        print(
            f"rows={len(rows)} backends={','.join(backends)} matches={len(predictions)} "
            f"mapped={mapped}/{len(predictions)} -> {args.out}",
            flush=True,
        )
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
