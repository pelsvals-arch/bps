#!/usr/bin/env python3
# ruff: noqa: E402
from __future__ import annotations

import argparse
import json
import logging
import math
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.baseline import EloRating, GlickoRating
from betdash.models.estimators import available_backends, fit_backend, predict_backend
from betdash.models.features import build_features
from betdash.normalize.models import CanonicalEvent

logger = logging.getLogger("train_sackmann_forecast")


def _feature_names(rows: list[dict[str, float]]) -> list[str]:
    names: set[str] = set()
    for r in rows:
        names.update(r.keys())
    return sorted(names)


def _vector(feats: dict[str, float], names: list[str]) -> list[float]:
    out = []
    for n in names:
        v = feats.get(n, 0.0)
        try:
            f = float(v)
        except Exception:
            f = 0.0
        out.append(f if math.isfinite(f) else 0.0)
    return out


@dataclass
class SackmannRow:
    event_uid: str
    start_at: datetime
    p1: str
    p2: str
    actual: int
    tour: str


def _to_dt(v: Any) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        dt = v
    else:
        try:
            dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except Exception:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def load_sackmann_training_rows(
    db_path: str, since: str, limit: int | None = None
) -> list[SackmannRow]:
    conn = sqlite3.connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        q = """
        SELECT tour, tourney_id, tourney_name, tourney_date, match_num, winner_id, loser_id, winner_name, loser_name
        FROM sackmann_matches
        WHERE tourney_date >= ?
          AND winner_name IS NOT NULL AND loser_name IS NOT NULL
          AND winner_name != '' AND loser_name != ''
        ORDER BY tourney_date, tourney_id, match_num
        """
        params: list[Any] = [since.replace("-", "")]
        if limit:
            q += " LIMIT ?"
            params.append(int(limit))
        rows = conn.execute(q, params).fetchall()
    finally:
        conn.close()
    out: list[SackmannRow] = []
    for r in rows:
        td = str(r["tourney_date"] or "")
        if len(td) != 8:
            continue
        try:
            start_at = datetime(int(td[:4]), int(td[4:6]), int(td[6:8]), 12, 0, tzinfo=timezone.utc)
        except Exception:
            continue
        p1 = f"name:{r['winner_name']}"
        p2 = f"name:{r['loser_name']}"
        uid = f"sackmann:{r['tour']}:{r['tourney_id']}:{r['match_num']}:{r['winner_id']}:{r['loser_id']}"
        out.append(SackmannRow(uid, start_at, p1, p2, 1, str(r["tour"] or "")))
    return out


def build_training_dataset(
    repo: Repository, rows: list[SackmannRow]
) -> tuple[list[list[float]], list[int], list[str]]:
    elo: dict[str, EloRating] = {}
    glicko: dict[str, GlickoRating] = {}
    feat_rows: list[dict[str, float]] = []
    y: list[int] = []
    for i, row in enumerate(rows):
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
        feat_rows.append(feats)
        y.append(int(row.actual))
        er.update(p1n, p2n, score_a=float(row.actual))
        gr.update(p1n, p2n, score_a=float(row.actual))
        if (i + 1) % 5000 == 0:
            logger.info("built %s/%s rows", i + 1, len(rows))
    names = _feature_names(feat_rows)
    X = [_vector(r, names) for r in feat_rows]
    return X, y, names


def tomorrow_events(repo: Repository) -> list[CanonicalEvent]:
    now = datetime.now(timezone.utc)
    tomorrow = (now + timedelta(days=1)).date()
    events = []
    for e in repo.events_for_resolution():
        start = _to_dt(getattr(e, "start_at", None))
        if start is None or start.date() != tomorrow:
            continue
        if str(getattr(e, "sport", "")) != "tennis":
            continue
        events.append(e)
    return events


def predict_tomorrow(
    repo: Repository,
    model: Any,
    backend: str,
    elo: dict[str, EloRating],
    glicko: dict[str, GlickoRating],
    feature_names: list[str],
) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    out = []
    for event in tomorrow_events(repo):
        pids = tuple(str(p) for p in (getattr(event, "participant_ids", None) or ()))
        if len(pids) < 2:
            continue
        p1, p2 = pids[0], pids[1]
        er = elo.setdefault("tennis", EloRating())
        gr = glicko.setdefault("tennis", GlickoRating())
        try:
            feats = build_features(event, repo, as_of=now, cached_results=[])
        except Exception:
            feats = {}
        feats["elo_p1"] = float(er.probability(p1, p2))
        feats["glicko_p1"] = float(gr.probability(p1, p2))
        feats = {
            k: float(v)
            for k, v in feats.items()
            if isinstance(v, (int, float)) and math.isfinite(float(v))
        }
        try:
            p1p = float(predict_backend(model, _vector(feats, feature_names)))
        except Exception as e:
            out.append({"event_uid": event.event_uid, "error": str(e)})
            continue
        out.append(
            {
                "event_uid": event.event_uid,
                "start_at": str(getattr(event, "start_at", "")),
                "p1": p1,
                "p2": p2,
                "p1_prob": p1p,
                "p2_prob": 1.0 - p1p,
            }
        )
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/betdash.sqlite")
    ap.add_argument("--since", default="2024-01-01")
    ap.add_argument("--limit", type=int, default=30000)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--jobs", type=int, default=4, help="Parallel backend workers")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    settings = Settings()
    repo = Repository(args.db)
    sack_rows = load_sackmann_training_rows(args.db, args.since, args.limit)
    logger.info("sackmann training rows: %s", len(sack_rows))
    X, y, feature_names = build_training_dataset(repo, sack_rows)

    # build elo/glicko state through full data for prediction-time ratings
    elo: dict[str, EloRating] = {"tennis": EloRating()}
    glicko: dict[str, GlickoRating] = {"tennis": GlickoRating()}
    for row in sack_rows:
        p1n = row.p1.replace("name:", "")
        p2n = row.p2.replace("name:", "")
        elo["tennis"].update(p1n, p2n, score_a=float(row.actual))
        glicko["tennis"].update(p1n, p2n, score_a=float(row.actual))

    backends = [b for b in available_backends() if settings.enable_tabpfn_v2 or b != "tabpfn_v2"]
    jobs = max(1, min(int(args.jobs), len(backends))) if backends else 1
    report: dict[str, Any] = {
        "training_rows": len(X),
        "backends": backends,
        "jobs": jobs,
        "predictions": {},
    }

    def _run_backend(backend: str):
        model = fit_backend(backend, X, y)
        preds = predict_tomorrow(repo, model, backend, elo, glicko, feature_names)
        return backend, preds

    if jobs == 1 or len(backends) <= 1:
        for backend in backends:
            try:
                _, preds = _run_backend(backend)
                report["predictions"][backend] = preds
                logger.info("%s: %s predictions", backend, len(preds))
            except Exception as e:
                report["predictions"][backend] = {"error": str(e)}
                logger.exception("backend %s failed", backend)
    else:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futs = {pool.submit(_run_backend, backend): backend for backend in backends}
            for fut in as_completed(futs):
                backend = futs[fut]
                try:
                    _, preds = fut.result()
                    report["predictions"][backend] = preds
                    logger.info("%s: %s predictions", backend, len(preds))
                except Exception as e:
                    report["predictions"][backend] = {"error": str(e)}
                    logger.exception("backend %s failed", backend)

    text = (
        json.dumps(report, ensure_ascii=False, indent=2)
        if args.json
        else json.dumps(report, ensure_ascii=False, indent=2)
    )
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
