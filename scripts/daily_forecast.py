#!/usr/bin/env python3
# ruff: noqa: E402
"""Evaluate today's matches and show tomorrow's predictions for all available models."""

from __future__ import annotations

import argparse
import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import sqlite3

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.markets.consensus import consensus_prob
from betdash.models.estimators import available_backends, fit_backend, predict_backend
from betdash.models.trainer import (
    TENNIS_ONLY_SPORT,
    Trainer,
    _numeric_features,
    _to_dt,
    build_features,
)
from betdash.normalize.name_resolver import SackmannNameResolver
from betdash.normalize.registry import EntityRegistry, normalize_event

_PLAYER_HISTORY_CACHE: dict[str, dict[str, Any]] = {}


def _repo_path(repo: Repository) -> str:
    path = getattr(repo, "path", None) or getattr(repo, "db_path", None)
    if not path:
        raise AttributeError("repository has no path")
    return str(path)


def _player_history(
    repo: Repository, resolver: SackmannNameResolver | None, name: str, limit: int = 5
) -> dict[str, Any] | None:
    raw = str(name or "").strip()
    if not raw:
        return None
    key = raw.lower()
    if key in _PLAYER_HISTORY_CACHE:
        return _PLAYER_HISTORY_CACHE[key]
    resolved = resolver.resolve(raw) if resolver else None
    if not resolved or resolved.score < 0.75:
        _PLAYER_HISTORY_CACHE[key] = None
        return None
    pname = resolved.canonical_name
    db_path = getattr(repo, "db_path", None) or getattr(repo, "path", None)
    try:
        connection = sqlite3.connect(str(db_path))
        try:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT tourney_date, tourney_name, surface, round, winner_name, loser_name, score
                FROM sackmann_matches
                WHERE winner_name=? OR loser_name=?
                ORDER BY tourney_date DESC, match_num DESC
                LIMIT ?
                """,
                (pname, pname, max(1, int(limit))),
            ).fetchall()
        finally:
            connection.close()
    except Exception:
        _PLAYER_HISTORY_CACHE[key] = None
        return None
    wins = losses = 0
    recent = []
    for r in rows:
        won = str(r["winner_name"]) == pname
        wins += 1 if won else 0
        losses += 0 if won else 1
        recent.append(
            {
                "date": r["tourney_date"],
                "tournament": r["tourney_name"],
                "surface": r["surface"],
                "round": r["round"],
                "result": "W" if won else "L",
                "score": r["score"],
                "opponent": str(r["loser_name"] if won else r["winner_name"]),
            }
        )
    out = {
        "resolved_name": pname,
        "resolve_score": round(resolved.score, 3),
        "recent_wins": wins,
        "recent_losses": losses,
        "recent_matches": recent,
    }
    _PLAYER_HISTORY_CACHE[key] = out
    return out


def _local_day_bounds(day_offset: int = 0) -> tuple[datetime, datetime, datetime]:
    now = datetime.now().astimezone()
    day = (now + timedelta(days=day_offset)).date()
    start = datetime(day.year, day.month, day.day, tzinfo=now.tzinfo)
    end = start + timedelta(days=1)
    return start, end, now


def _in_day(value: Any, start: datetime, end: datetime) -> bool:
    dt = _to_dt(value)
    if dt is None:
        return False
    local = dt.astimezone(start.tzinfo)
    return start <= local < end


def _settled_rows(repo: Repository, day_start: datetime, day_end: datetime) -> list[dict[str, Any]]:
    results = {str(r["event_uid"]): r for r in repo.results()}
    preds = repo.predictions(limit=5000)
    by_event: dict[str, list[dict[str, Any]]] = {}
    for p in preds:
        by_event.setdefault(str(p.get("event_uid")), []).append(p)

    rows: list[dict[str, Any]] = []
    for event in repo.events_for_resolution():
        if not _in_day(event.start_at, day_start, day_end):
            continue
        if not _is_real_match_event(event):
            continue
        result = results.get(event.event_uid)
        event_preds = by_event.get(event.event_uid, [])
        rows.append(
            {
                "event": event,
                "result": result,
                "predictions": event_preds,
            }
        )
    rows.sort(
        key=lambda r: _to_dt(r["event"].start_at) or datetime.min.replace(tzinfo=timezone.utc)
    )
    return rows


def _actual_for_event(trainer: Trainer, event: Any, result: dict[str, Any] | None) -> int | None:
    if result is None:
        return None
    return trainer._actual_for_event(event, result)


def evaluate_today(repo: Repository, settings: Settings) -> dict[str, Any]:
    day_start, day_end, now = _local_day_bounds(0)
    trainer = Trainer(repo, settings)
    rows = _settled_rows(repo, day_start, day_end)
    evaluated: list[dict[str, Any]] = []
    brier_sum = 0.0
    log_sum = 0.0
    n_scored = 0
    correct = 0

    for row in rows:
        event = row["event"]
        result = row["result"]
        preds = [
            p
            for p in row["predictions"]
            if p.get("market") == "match_winner" and p.get("outcome") in {"p1", "p2"}
        ]
        p1 = next((p for p in preds if p.get("outcome") == "p1"), None)
        p2 = next((p for p in preds if p.get("outcome") == "p2"), None)
        actual = _actual_for_event(trainer, event, result)
        model_p1 = float(p1["model_prob"]) if p1 and p1.get("model_prob") is not None else None
        model_p1 = min(max(model_p1, 1e-6), 1 - 1e-6) if model_p1 is not None else None

        score = None
        if actual is not None and model_p1 is not None:
            b = (model_p1 - actual) ** 2
            ll = -(actual * math.log(model_p1) + (1 - actual) * math.log(1 - model_p1))
            pred_side = "p1" if model_p1 >= 0.5 else "p2"
            actual_side = "p1" if actual == 1 else "p2"
            is_correct = pred_side == actual_side
            brier_sum += b
            log_sum += ll
            n_scored += 1
            correct += 1 if is_correct else 0
            score = {"brier": b, "log_loss": ll, "correct": is_correct}

        evaluated.append(
            {
                "event_uid": event.event_uid,
                "start_at": str(event.start_at),
                "p1": event.participant_ids[0] if len(event.participant_ids) > 0 else None,
                "p2": event.participant_ids[1] if len(event.participant_ids) > 1 else None,
                "actual_p1": actual,
                "result_score": (result or {}).get("score"),
                "model_p1": model_p1,
                "bookmaker": (p1 or p2 or {}).get("bookmaker"),
                "score": score,
            }
        )

    return {
        "date": day_start.date().isoformat(),
        "generated_at": now.isoformat(),
        "matches": len(evaluated),
        "settled_scored": n_scored,
        "accuracy": (correct / n_scored) if n_scored else None,
        "brier": (brier_sum / n_scored) if n_scored else None,
        "log_loss": (log_sum / n_scored) if n_scored else None,
        "events": evaluated,
    }


def _tomorrow_events(repo: Repository, day_start: datetime, day_end: datetime) -> list[Any]:
    events = [
        e
        for e in repo.events_for_resolution()
        if _in_day(e.start_at, day_start, day_end) and str(e.sport) == TENNIS_ONLY_SPORT
    ]
    events.sort(key=lambda e: _to_dt(e.start_at) or datetime.max.replace(tzinfo=timezone.utc))
    return events


def _bookmaker_tomorrow_events(
    settings: Settings, day_start: datetime, day_end: datetime
) -> list[Any]:
    """Fetch tomorrow's tennis events from live bookmaker lines (best-effort)."""
    try:
        from betdash.app.dashboard import default_adapters
    except Exception:
        return []
    registry = EntityRegistry.default()
    events: dict[str, Any] = {}
    for adapter in default_adapters(settings):
        try:
            raws = adapter.fetch_snapshot()
        except Exception:
            continue
        for raw in raws or []:
            try:
                canonical = normalize_event(raw, registry)
            except Exception:
                continue
            if canonical is None:
                continue
            if str(getattr(canonical, "sport", "")) != TENNIS_ONLY_SPORT:
                continue
            if not _in_day(getattr(canonical, "start_at", None), day_start, day_end):
                continue
            uid = str(getattr(canonical, "event_uid", ""))
            if uid:
                events[uid] = canonical
    return sorted(
        events.values(),
        key=lambda e: _to_dt(e.start_at) or datetime.max.replace(tzinfo=timezone.utc),
    )


def _training_rows(trainer: Trainer) -> list[dict[str, Any]]:
    rows = trainer._state.get("processed_rows") or []
    if isinstance(rows, list) and rows:
        return [r for r in rows if isinstance(r, dict) and "features" in r and "actual" in r]
    return []


def _sackmann_training_rows(
    repo: Repository, since: str = "2024-01-01", limit: int = 5000
) -> list[dict[str, Any]]:
    try:
        from train_sackmann_forecast import load_sackmann_training_rows

        from betdash.models.baseline import EloRating, GlickoRating
        from betdash.normalize.models import CanonicalEvent
    except Exception:
        return []
    try:
        sack_rows = load_sackmann_training_rows(_repo_path(repo), since, limit)
    except Exception:
        return []
    if not sack_rows:
        return []
    elo: dict[str, EloRating] = {}
    glicko: dict[str, GlickoRating] = {}
    out: list[dict[str, Any]] = []
    for row in sack_rows:
        sport = "tennis"
        event = CanonicalEvent(
            event_uid=row.event_uid,
            sport=sport,
            league=row.tour.upper(),
            participant_ids=(row.p1, row.p2),
            start_at=row.start_at,
            mapping_confidence=1.0,
        )
        er = elo.setdefault(sport, EloRating())
        gr = glicko.setdefault(sport, GlickoRating())
        try:
            feats = build_features(event, repo, as_of=row.start_at, cached_results=[])
        except Exception:
            feats = {}
        p1n = row.p1.replace("name:", "")
        p2n = row.p2.replace("name:", "")
        feats["elo_p1"] = float(er.probability(p1n, p2n)) if p1n and p2n else 0.5
        feats["glicko_p1"] = float(gr.probability(p1n, p2n)) if p1n and p2n else 0.5
        feats = {
            k: float(v)
            for k, v in feats.items()
            if isinstance(v, (int, float)) and math.isfinite(float(v))
        }
        out.append({"features": feats, "actual": int(row.actual)})
        er.update(p1n, p2n, score_a=float(row.actual))
        gr.update(p1n, p2n, score_a=float(row.actual))
    return out


def _fit_for_backend(
    rows: list[dict[str, Any]], backend: str, settings: Settings
) -> dict[str, Any] | None:
    if not rows:
        return None
    numeric = [_numeric_features(r["features"]) for r in rows]
    feature_names = sorted({k for row in numeric for k in row})
    X = [[row.get(k, 0.0) for k in feature_names] for row in numeric]
    y = [int(r["actual"]) for r in rows]
    try:
        model = fit_backend(
            backend,  # type: ignore[arg-type]
            X,
            y,
            model_path=settings.tabpfn_v2_model_path if backend == "tabpfn_v2" else None,
        )
    except Exception as exc:
        return {"type": backend, "error": str(exc), "features": feature_names}
    return {"type": backend, "model": model, "features": feature_names}


def _is_real_match_event(event: Any) -> bool:
    pids = [str(p) for p in (getattr(event, "participant_ids", None) or []) if str(p).strip()]
    if len(pids) < 2:
        return False
    bad = {"1 й сет", "2 й сет", "3 й сет", "4 й сет", "5 й сет", "1st set", "2nd set"}
    for p in pids[:2]:
        name = p.replace("name:", "").strip().lower()
        if not name or name in bad or name.isdigit():
            return False
    return True


def _market_prediction(event: Any, repo: Repository) -> dict[str, Any]:
    """Market consensus probability baseline (works without training data)."""
    try:
        snaps = [
            s
            for s in repo.last_snapshots(event.event_uid)
            if str(getattr(s, "market", "")) == "match_winner"
        ]
    except Exception:
        snaps = []
    if not snaps:
        return {
            "p1": 0.5,
            "p2": 0.5,
            "coverage": 0,
            "source": "neutral_prior",
            "reason": "no odds snapshots",
        }
    p1, coverage = consensus_prob(snaps, "p1")
    if coverage < 1 or not math.isfinite(float(p1)) or p1 <= 0 or p1 >= 1:
        odds_p1 = [
            float(s.odds_decimal)
            for s in snaps
            if str(getattr(s, "outcome", "")) == "p1"
            and float(getattr(s, "odds_decimal", 0) or 0) > 1
        ]
        odds_p2 = [
            float(s.odds_decimal)
            for s in snaps
            if str(getattr(s, "outcome", "")) == "p2"
            and float(getattr(s, "odds_decimal", 0) or 0) > 1
        ]
        if odds_p1 and odds_p2:
            imp1, imp2 = 1 / max(odds_p1), 1 / max(odds_p2)
            total = imp1 + imp2
            p1 = imp1 / total if total > 0 else 0.5
            coverage = 1
        else:
            return {
                "p1": 0.5,
                "p2": 0.5,
                "coverage": 0,
                "source": "neutral_prior",
                "reason": "no market probability",
            }
    p1 = min(max(float(p1), 1e-6), 1 - 1e-6)
    return {"p1": p1, "p2": 1.0 - p1, "coverage": int(coverage), "source": "market_consensus"}


def _feature_coverage(vector: list[float]) -> dict[str, float | int | bool]:
    total = len(vector)
    nonzero = sum(1 for v in vector if abs(float(v)) > 1e-12)
    ratio = (nonzero / total) if total else 0.0
    return {"feature_total": total, "feature_nonzero": nonzero, "feature_coverage": ratio}


def _blend_with_market(
    p_model: float, market: dict[str, Any], coverage: dict[str, Any]
) -> tuple[float, str, str | None]:
    market_p1 = market.get("p1")
    has_market = (
        market_p1 is not None
        and str(market.get("source") or "") != "neutral_prior"
        and math.isfinite(float(market_p1))
        and 0.0 < float(market_p1) < 1.0
    )
    ratio = float(coverage.get("feature_coverage") or 0.0)
    degenerate = p_model <= 0.001 or p_model >= 0.999
    low_coverage = ratio < 0.35
    if degenerate or low_coverage:
        if has_market:
            return float(market_p1), "market_fallback", "degenerate_model_or_low_feature_coverage"
        return 0.5, "neutral_fallback", "degenerate_model_or_low_feature_coverage"
    if has_market:
        # Conservative blend: market remains anchor until live feature quality is proven.
        alpha = 0.25 if ratio < 0.6 else 0.4
        p = alpha * p_model + (1 - alpha) * float(market_p1)
        return min(max(p, 1e-6), 1 - 1e-6), "blend_market_model", None
    return p_model, "model_only", "no_market"


def _predict_event(
    model_info: dict[str, Any],
    event: Any,
    repo: Repository,
    *,
    market: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if model_info is None:
        return {"error": "no training data"}
    if "error" in model_info:
        return {"error": model_info["error"]}
    model = model_info.get("model")
    features_names = model_info.get("features") or []
    try:
        feats = build_features(event, repo, as_of=datetime.now(timezone.utc))
    except Exception as exc:
        return {"error": f"features: {exc}"}
    numeric = _numeric_features(feats)
    vector = [float(numeric.get(k, 0.0)) for k in features_names]
    try:
        prob = float(predict_backend(model, vector))
    except Exception as exc:
        return {"error": str(exc)}
    prob = min(max(prob, 1e-6), 1 - 1e-6)
    coverage = _feature_coverage(vector)
    p_final, decision, warning = _blend_with_market(prob, market or {}, coverage)
    out: dict[str, Any] = {
        "p1": p_final,
        "p2": 1.0 - p_final,
        "p_model": prob,
        "decision": decision,
        **coverage,
    }
    if warning:
        out["warning"] = warning
    return out


def predict_tomorrow_all_models(
    repo: Repository,
    settings: Settings,
    *,
    include_bookmakers: bool = False,
    jobs: int = 4,
    train_sackmann: bool = False,
) -> dict[str, Any]:
    day_start, day_end, now = _local_day_bounds(1)
    events = _tomorrow_events(repo, day_start, day_end)
    source = "db"
    if include_bookmakers:
        live = _bookmaker_tomorrow_events(settings, day_start, day_end)
        seen = {str(getattr(e, "event_uid", "")) for e in events}
        for e in live:
            uid = str(getattr(e, "event_uid", ""))
            if uid and uid not in seen:
                events.append(e)
                seen.add(uid)
        events.sort(key=lambda e: _to_dt(e.start_at) or datetime.max.replace(tzinfo=timezone.utc))
        source = "db+bookmakers" if events else "bookmakers"
    events = [e for e in events if _is_real_match_event(e)]
    trainer = Trainer(repo, settings)
    rows = _training_rows(trainer)
    training_source = "checkpoint"
    if not rows and train_sackmann:
        rows = _sackmann_training_rows(repo)
        training_source = "sackmann" if rows else "none"
    backends = [b for b in available_backends() if settings.enable_tabpfn_v2 or b != "tabpfn_v2"]
    if not backends:
        backends = ["logreg"]

    jobs = max(1, min(int(jobs or 4), len(backends))) if backends else 1
    models: dict[str, Any] = {}
    if jobs <= 1 or len(backends) <= 1:
        for backend in backends:
            models[backend] = _fit_for_backend(rows, backend, settings)
    else:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futs = {
                pool.submit(_fit_for_backend, rows, backend, settings): backend
                for backend in backends
            }
            for fut in as_completed(futs):
                models[futs[fut]] = fut.result()

    out_events: list[dict[str, Any]] = []
    try:
        _resolver = SackmannNameResolver.from_db(_repo_path(repo))
    except Exception:
        _resolver = None
    for event in events:
        per_model: dict[str, Any] = {}
        market = _market_prediction(event, repo)
        per_model["market"] = market
        for backend, model_info in models.items():
            pred = _predict_event(model_info, event, repo, market=market)
            if (
                isinstance(pred, dict)
                and pred.get("error") == "no training data"
                and "error" not in market
            ):
                pred = {**market, "fallback": "market", "reason": "no training data"}
            per_model[backend] = pred
        p1n = event.participant_ids[0] if len(event.participant_ids) > 0 else None
        p2n = event.participant_ids[1] if len(event.participant_ids) > 1 else None
        out_events.append(
            {
                "event_uid": event.event_uid,
                "start_at": str(event.start_at),
                "league": event.league,
                "p1": p1n,
                "p2": p2n,
                "p1_history": _player_history(repo, _resolver, p1n or ""),
                "p2_history": _player_history(repo, _resolver, p2n or ""),
                "models": per_model,
            }
        )

    return {
        "date": day_start.date().isoformat(),
        "generated_at": now.isoformat(),
        "source": source,
        "training_source": training_source,
        "backends": ["market", *backends],
        "training_rows": len(rows),
        "matches": len(out_events),
        "events": out_events,
        "note": (
            "No training rows in checkpoint; ML backends fall back to market consensus where available."
            if not rows
            else f"ML models trained on {training_source} rows={len(rows)}; market consensus also shown."
        ),
    }


def _fmt_pct(value: float | None) -> str:
    if value is None or not math.isfinite(float(value)):
        return "n/a"
    return f"{float(value) * 100:.1f}%"


def render_report(today: dict[str, Any], tomorrow: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# Прогнозы BetDash")
    lines.append("")
    lines.append(f"Сгенерировано: {today.get('generated_at')}")
    lines.append("")
    lines.append(f"## Сегодня ({today['date']}) — оценка")
    lines.append(
        f"Матчей: {today['matches']}, оценено с результатом: {today['settled_scored']}, "
        f"accuracy: {_fmt_pct(today['accuracy'])}, Brier: {today['brier'] if today['brier'] is not None else 'n/a'}, "
        f"LogLoss: {today['log_loss'] if today['log_loss'] is not None else 'n/a'}"
    )
    for e in today["events"]:
        actual = e.get("actual_p1")
        actual_s = "p1" if actual == 1 else "p2" if actual == 0 else "—"
        pred_s = _fmt_pct(e.get("model_p1"))
        score = e.get("score") or {}
        ok = "ok" if score.get("correct") else "miss" if score else "pending"
        lines.append(
            f"- {e['start_at']} | {e['p1']} vs {e['p2']} | pred p1={pred_s} | actual={actual_s} | {ok} | {e.get('result_score') or ''}"
        )
    if not today["events"]:
        lines.append("- Нет матчей на сегодня в canonical_events.")

    lines.append("")
    lines.append(f"## Завтра ({tomorrow['date']}) — прогнозы всеми моделями")
    lines.append(
        f"Матчей: {tomorrow['matches']}, источник: {tomorrow.get('source', 'db')}, training_rows: {tomorrow['training_rows']}, модели: {', '.join(tomorrow['backends'])}"
    )
    if tomorrow.get("note"):
        lines.append(f"Примечание: {tomorrow['note']}")
    for e in tomorrow["events"]:
        lines.append(f"- {e['start_at']} | {e['league']} | {e['p1']} vs {e['p2']}")
        for backend, pred in e["models"].items():
            if not isinstance(pred, dict):
                lines.append(f"  - {backend}: n/a")
                continue
            if pred.get("error"):
                lines.append(f"  - {backend}: error={pred['error']}")
                continue
            lines.append(
                f"  - {backend}: p1={_fmt_pct(pred.get('p1'))} p2={_fmt_pct(pred.get('p2'))}"
            )
    if not tomorrow["events"]:
        lines.append("- Нет теннисных матчей на завтра в canonical_events.")
    return "\n".join(lines)


def _repo_without_sackmann(db_path: str) -> tuple[Repository, Path]:
    """Copy DB to temp and drop Sackmann tables for no-sackmann evaluation."""
    import sqlite3
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="betdash-nosack-")) / "nosackmann.sqlite"
    src = sqlite3.connect(db_path)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    repo = Repository(str(tmp))
    with repo._connect() as conn:
        for tbl in ["sackmann_matches", "sackmann_player_agg"]:
            conn.execute(f"DROP TABLE IF EXISTS {tbl}")
        conn.commit()
    return repo, tmp


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=None, help="Path to SQLite DB (default: Settings.db_path)")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    parser.add_argument("--out", default=None, help="Write report to file")
    parser.add_argument(
        "--bookmakers",
        action="store_true",
        help="Also fetch tomorrow matches from live bookmaker lines",
    )
    parser.add_argument("--jobs", type=int, default=4, help="Parallel backend fit jobs")
    parser.add_argument(
        "--no-sackmann",
        action="store_true",
        help="Evaluate without Sackmann tables (uses temp DB copy)",
    )
    parser.add_argument(
        "--train-sackmann",
        action="store_true",
        help="Allow training ML backends on Sackmann history when checkpoint rows are empty (off by default; Sackmann is stale for many current players)",
    )
    args = parser.parse_args()

    settings = Settings()
    db_path = args.db or settings.db_path
    tmp_path: Path | None = None
    try:
        if args.no_sackmann:
            repo, tmp_path = _repo_without_sackmann(db_path)
        else:
            repo = Repository(db_path)

        today = evaluate_today(repo, settings)
        tomorrow = predict_tomorrow_all_models(
            repo,
            settings,
            include_bookmakers=args.bookmakers,
            jobs=args.jobs,
            train_sackmann=args.train_sackmann,
        )
        payload = {"today": today, "tomorrow": tomorrow}
        if args.no_sackmann:
            payload["mode"] = "no_sackmann"

        text = (
            json.dumps(payload, ensure_ascii=False, indent=2, default=str)
            if args.json
            else render_report(today, tomorrow)
        )
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        print(text)
        return 0
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
                tmp_path.parent.rmdir()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
