#!/usr/bin/env python3
# ruff: noqa: E402
"""Report honest time-holdout quality from the trainer checkpoint rows.

The newest ``--days`` of resolved rows are predicted by a model fitted only
on the older rows. No holdout row participates in the fit.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from betdash.analytics.holdout import (
    bootstrap_delta_ci,
    evaluate_holdout,
    segment_report,
    time_holdout,
)
from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.estimators import available_backends
from betdash.models.trainer import Trainer


def load_checkpoint_rows(checkpoint_dir: str | Path) -> list[dict[str, Any]]:
    path = Path(checkpoint_dir) / "trainer_checkpoint.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("processed_rows") if isinstance(data, dict) else None
    return [
        row for row in rows or [] if isinstance(row, dict) and "features" in row and "actual" in row
    ]


def _perf_row(trainer: Trainer, model: Any, row: dict[str, Any]) -> dict[str, Any]:
    prob = trainer._predict_with_model(model, row.get("features") or {})
    coverage = int(row.get("market_coverage") or 0)
    market = row.get("market_p1") if coverage >= 2 else None
    features = row.get("features") or {}
    surface = features.get("surface_name") if isinstance(features, dict) else None
    return {
        "event_uid": row.get("event_uid"),
        "event_start_at": row.get("event_start_at"),
        "observed_at": row.get("observed_at"),
        "model_prob": prob,
        "market_prob": market,
        "actual": row.get("actual"),
        "coverage": coverage,
        "odds": row.get("offered_odds"),
        "market": row.get("market") or "match_winner",
        "surface": surface,
    }


def build_report(
    rows: list[dict[str, Any]],
    days: int,
    trainer: Trainer,
    resamples: int = 1000,
    seed: int = 7,
) -> dict[str, Any]:
    train_rows, holdout_rows = time_holdout(rows, days=days)
    preferred = str(trainer._state.get("model_backend") or "") or None
    if preferred not in available_backends():
        preferred = None
    model = (
        trainer._fit_model(
            train_rows,
            skip_comparison=True,
            preferred_backend=preferred,
            record_state=False,
        )
        if train_rows
        else None
    )
    perf = [_perf_row(trainer, model, row) for row in holdout_rows]
    return {
        "days": int(days),
        "rows": len(rows),
        "train_rows": len(train_rows),
        "holdout_rows": len(holdout_rows),
        "model_type": model.get("type") if isinstance(model, dict) else None,
        "holdout": evaluate_holdout(perf),
        "bootstrap": bootstrap_delta_ci(perf, n=resamples, seed=seed),
        "segments": segment_report(perf),
    }


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    try:
        return f"{float(value):.4f}"
    except (TypeError, ValueError):
        return str(value)


def render_report(report: dict[str, Any]) -> str:
    holdout = report["holdout"]
    lines = [
        f"Holdout: last {report['days']} days "
        f"({report['holdout_rows']}/{report['rows']} rows, model={report['model_type'] or 'none'})",
        f"  n={holdout['n']} log_loss={_fmt(holdout['log_loss'])} "
        f"brier={_fmt(holdout['brier'])} accuracy={_fmt(holdout['accuracy'])} "
        f"ece={_fmt(holdout['ece'])}",
        f"  market log_loss={_fmt(holdout['market_log_loss'])} "
        f"delta log_loss={_fmt(holdout['delta_log_loss'])} "
        f"delta brier={_fmt(holdout['delta_brier'])}",
    ]
    ci = report["bootstrap"]["delta_log_loss"]
    lines.append(
        f"  95% CI delta log-loss: [{_fmt(ci['lo'])}, {_fmt(ci['hi'])}] mean={_fmt(ci['mean'])}"
    )
    for dimension, buckets in report["segments"].items():
        for label, segment in buckets.items():
            lines.append(
                f"  {dimension}/{label}: n={segment['n']} "
                f"log_loss={_fmt(segment['log_loss'])} "
                f"delta={_fmt(segment['delta_log_loss'])}"
            )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=None, help="Holdout window in days")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    parser.add_argument(
        "--checkpoint-dir",
        default=None,
        help="Trainer checkpoint directory (default: Settings.checkpoint_dir)",
    )
    parser.add_argument("--bootstrap", type=int, default=1000, help="Bootstrap resamples")
    parser.add_argument("--seed", type=int, default=7, help="Bootstrap seed")
    args = parser.parse_args()

    settings = Settings()
    days = settings.holdout_days if args.days is None else args.days
    checkpoint_dir = args.checkpoint_dir or settings.checkpoint_dir
    rows = load_checkpoint_rows(checkpoint_dir)
    trainer = Trainer(Repository(settings.db_path, init=False), settings)
    report = build_report(rows, days, trainer, args.bootstrap, args.seed)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    else:
        print(render_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
