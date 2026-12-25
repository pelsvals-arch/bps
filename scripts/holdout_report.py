#!/usr/bin/env python3
# ruff: noqa: E402
"""Report honest time-holdout quality from the trainer checkpoint rows.

The newest ``--days`` of resolved rows are predicted by a model fitted only
on the older rows. No holdout row participates in the fit. Calibration curves
are also fitted on pre-holdout OOF only; the holdout columns are checks.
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

from betdash.analytics.calibration import (
    MARKET_CALIBRATION_GROUPS,
    apply_market_calibration,
    calibration_report,
    compare_calibration_methods,
    fit_market_calibration,
    market_group,
)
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


def _group_of(row: dict[str, Any]) -> str:
    return market_group(str(row.get("market") or "match_winner"))


def _reliability(pairs: list[tuple[float, int]], bins: int) -> dict[str, Any]:
    report = calibration_report(pairs, bins=bins)
    return {
        "n": report["n"],
        "log_loss": report["log_loss"],
        "brier": report["brier"],
        "ece": report["ece"],
        "bins": report["bins"],
    }


def build_report(
    rows: list[dict[str, Any]],
    days: int,
    trainer: Trainer,
    resamples: int = 1000,
    seed: int = 7,
    bins: int = 10,
    method_min_samples: int | None = None,
) -> dict[str, Any]:
    minimum = (
        int(getattr(trainer.settings, "calibration_min_samples", 100) or 0)
        if method_min_samples is None
        else int(method_min_samples)
    )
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

    oof_by_group: dict[str, list[tuple[float, int]]] = {}
    if train_rows:
        for prob, actual, source in trainer._walk_forward_oof_rows(train_rows):
            group = _group_of(source or {})
            if group:
                oof_by_group.setdefault(group, []).append((float(prob), int(actual)))
    holdout_by_group: dict[str, list[dict[str, Any]]] = {}
    for row in perf:
        group = _group_of(row)
        if group:
            holdout_by_group.setdefault(group, []).append(row)

    calibration = fit_market_calibration(oof_by_group, min_samples=minimum)
    groups: dict[str, dict[str, Any]] = {}
    for group in MARKET_CALIBRATION_GROUPS:
        oof_pairs = oof_by_group.get(group, [])
        holdout_group = holdout_by_group.get(group, [])
        raw_pairs = [(float(r["model_prob"]), int(r["actual"])) for r in holdout_group]
        calibrated_pairs = [
            (apply_market_calibration(calibration, group, prob)[0], actual)
            for prob, actual in raw_pairs
        ]
        groups[group] = {
            "pre_holdout_oof": _reliability(oof_pairs, bins),
            "holdout_raw": _reliability(raw_pairs, bins),
            "holdout_calibrated": _reliability(calibrated_pairs, bins),
            "calibration": calibration.get(group),
            "method_comparison": (
                compare_calibration_methods(oof_pairs, min_samples=minimum) if oof_pairs else None
            ),
        }
    return {
        "days": int(days),
        "rows": len(rows),
        "train_rows": len(train_rows),
        "holdout_rows": len(holdout_rows),
        "model_type": model.get("type") if isinstance(model, dict) else None,
        "method_min_samples": minimum,
        "holdout": evaluate_holdout(perf),
        "bootstrap": bootstrap_delta_ci(perf, n=resamples, seed=seed),
        "segments": segment_report(perf),
        "groups": groups,
    }


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    try:
        return f"{float(value):.4f}"
    except (TypeError, ValueError):
        return str(value)


def _summary_line(label: str, entry: dict[str, Any]) -> str:
    return (
        f"  {label:<20} n={entry['n']:<5} log_loss={_fmt(entry['log_loss'])} "
        f"brier={_fmt(entry['brier'])} ece={_fmt(entry['ece'])} auc={_fmt(entry.get('auc'))}"
    )


def _render_bins(bins: list[dict[str, Any]], indent: str = "      ") -> list[str]:
    lines = [f"{indent}{'bin':<12}{'n':>5}{'pred':>9}{'observed':>10}{'gap':>9}  direction"]
    for bucket in bins:
        lines.append(
            f"{indent}{bucket['bin_lo']:.1f}-{bucket['bin_hi']:.1f}    "
            f"{int(bucket['count']):>5}{bucket['avg_pred']:>9.3f}"
            f"{bucket['avg_actual']:>10.3f}{bucket['gap']:>+9.3f}  {bucket['direction']}"
        )
    return lines


def _render_group(group: str, entry: dict[str, Any]) -> list[str]:
    oof = entry["pre_holdout_oof"]
    raw = entry["holdout_raw"]
    calibrated = entry["holdout_calibrated"]
    if not oof["n"] and not raw["n"]:
        return [f"  {group}: no rows"]
    lines = [f"  {group}:"]
    lines.append(_summary_line("pre-holdout OOF", oof))
    lines.append(_summary_line("holdout raw", raw))
    lines.append(_summary_line("holdout calibrated", calibrated))
    if raw["bins"]:
        lines.extend(_render_bins(raw["bins"]))
    comparison = entry.get("method_comparison") or {}
    if comparison:
        folds = comparison.get("folds") or []
        methods = comparison.get("methods") or {}
        ranked = sorted(
            methods.items(), key=lambda item: float(item[1]["log_loss"] or float("inf"))
        )
        summary = ", ".join(f"{name}={_fmt(scores['log_loss'])}" for name, scores in ranked[:4])
        lines.append(
            f"    method comparison (pre-holdout only, min_samples="
            f"{comparison.get('min_samples')}): {len(folds)} fold(s), "
            f"best={comparison.get('best') or 'n/a'} ({summary}) -> {comparison.get('reason')}"
        )
    return lines


def render_report(report: dict[str, Any]) -> str:
    holdout = report["holdout"]
    lines = [
        f"Holdout: last {report['days']} days "
        f"({report['holdout_rows']}/{report['rows']} rows, model={report['model_type'] or 'none'})",
        f"  n={holdout['n']} log_loss={_fmt(holdout['log_loss'])} "
        f"brier={_fmt(holdout['brier'])} accuracy={_fmt(holdout['accuracy'])} "
        f"ece={_fmt(holdout['ece'])} auc={_fmt(holdout.get('auc'))}",
        f"  market log_loss={_fmt(holdout['market_log_loss'])} "
        f"delta log_loss={_fmt(holdout['delta_log_loss'])} "
        f"delta brier={_fmt(holdout['delta_brier'])} "
        f"market auc={_fmt(holdout.get('market_auc'))}",
    ]
    calibration = holdout.get("calibration") or {}
    decomposition = holdout.get("brier_decomposition") or {}
    lines.append(
        f"  calibration slope={_fmt(calibration.get('slope'))} "
        f"intercept={_fmt(calibration.get('intercept'))} | "
        f"brier decomposition: reliability={_fmt(decomposition.get('reliability'))} "
        f"resolution={_fmt(decomposition.get('resolution'))} "
        f"uncertainty={_fmt(decomposition.get('uncertainty'))}"
    )
    ci = report["bootstrap"]["delta_log_loss"]
    lines.append(
        f"  95% CI delta log-loss: [{_fmt(ci['lo'])}, {_fmt(ci['hi'])}] mean={_fmt(ci['mean'])}"
    )
    lines.append("")
    lines.append("Calibration by market group (holdout columns are checks, not selection):")
    for group, entry in report["groups"].items():
        lines.extend(_render_group(group, entry))
    lines.append("")
    lines.append("Segments:")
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
    parser.add_argument("--bins", type=int, default=10, help="Reliability bins")
    parser.add_argument(
        "--method-min-samples",
        type=int,
        default=None,
        help="Minimum fit samples for the calibration method comparison "
        "(default: Settings.calibration_min_samples)",
    )
    args = parser.parse_args()

    settings = Settings()
    days = settings.holdout_days if args.days is None else args.days
    checkpoint_dir = args.checkpoint_dir or settings.checkpoint_dir
    rows = load_checkpoint_rows(checkpoint_dir)
    trainer = Trainer(Repository(settings.db_path, init=False), settings)
    report = build_report(
        rows,
        days,
        trainer,
        args.bootstrap,
        args.seed,
        args.bins,
        args.method_min_samples,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    else:
        print(render_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
