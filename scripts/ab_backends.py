#!/usr/bin/env python3
# ruff: noqa: E402
"""A/B model backends on the honest time holdout.

Backends are fitted on the pre-holdout rows only and scored on the newest
``--days`` of resolved rows. TabPFN is recommended for enablement only
when the holdout CI for its delta log-loss excludes zero in its favour.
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

from betdash.analytics.holdout import bootstrap_delta_ci, evaluate_holdout, time_holdout
from betdash.config import Settings
from betdash.models.estimators import (
    BackendName,
    available_backends,
    blend_pairs,
    collect_backend_holdout,
)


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


def _comparison_rows(
    pairs: list[tuple[float, int, dict[str, Any]]],
    baseline: list[tuple[float, int, dict[str, Any]]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index, (prob, actual, row) in enumerate(pairs):
        if index >= len(baseline):
            break
        baseline_prob, baseline_actual = baseline[index][0], baseline[index][1]
        if baseline_actual != actual:
            continue
        rows.append(
            {
                "event_uid": (row or {}).get("event_uid"),
                "model_prob": prob,
                "market_prob": baseline_prob,
                "actual": actual,
            }
        )
    return rows


def _scores(pairs: list[tuple[float, int, dict[str, Any]]]) -> dict[str, Any]:
    return evaluate_holdout([{"model_prob": p, "actual": a} for p, a, _ in pairs])


def _blend_entry(
    predictions: dict[str, list[tuple[float, int, dict[str, Any]]]],
    report: dict[str, dict[str, Any]],
    baseline: str | None,
    resamples: int,
    seed: int,
) -> dict[str, Any] | None:
    eligible = sorted(
        (name for name in report if name != "tabpfn" and int(report[name].get("n") or 0) > 0),
        key=lambda name: float(report[name]["log_loss"]),
    )
    if len(eligible) < 2:
        return None
    blended = blend_pairs(predictions[eligible[0]], predictions[eligible[1]])
    if not blended:
        return None
    rows = (
        _comparison_rows(blended, predictions[baseline])
        if baseline is not None
        else [{"model_prob": p, "actual": a} for p, a, _ in blended]
    )
    return {
        "components": eligible[:2],
        **evaluate_holdout(rows),
        "ci": bootstrap_delta_ci(rows, n=resamples, seed=seed),
    }


def tabpfn_decision(report: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Enable TabPFN only when the holdout CI clearly favours it."""
    entry = report.get("tabpfn") or {}
    ci = (entry.get("ci") or {}).get("delta_log_loss") or {}
    lo = ci.get("lo")
    if int(entry.get("n") or 0) > 0 and lo is not None and float(lo) > 0:
        return {
            "enable": True,
            "reason": "holdout 95% CI for delta log-loss excludes 0 in favour of tabpfn",
        }
    if int(entry.get("n") or 0) == 0:
        return {"enable": False, "reason": "no tabpfn holdout predictions"}
    return {
        "enable": False,
        "reason": "holdout CI includes 0 or favours the baseline; keep it disabled",
    }


def blend_decision(report: dict[str, dict[str, Any]]) -> dict[str, Any]:
    candidates = {
        name: entry
        for name, entry in report.items()
        if name != "tabpfn" and int(entry.get("n") or 0) > 0
    }
    if not candidates:
        return {"backend": None, "reason": "no holdout predictions"}
    best = min(candidates, key=lambda name: float(candidates[name]["log_loss"]))
    return {"backend": best, "reason": "lowest holdout log-loss among candidates"}


def _fallback_holdout(
    rows: list[dict[str, Any]], holdout_fraction: float = 0.2
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ordered = sorted(
        rows, key=lambda row: row.get("event_start_at") or row.get("observed_at") or ""
    )
    if len(ordered) < 5:
        return ordered, []
    cut = max(1, int(len(ordered) * (1.0 - holdout_fraction)))
    cut = min(cut, len(ordered) - 1)
    train, holdout = ordered[:cut], ordered[cut:]
    if not train or not holdout:
        return ordered, []
    return train, holdout


def build_report(
    rows: list[dict[str, Any]],
    days: int,
    names: list[BackendName],
    resamples: int = 1000,
    seed: int = 7,
    *,
    model_path: str | None = None,
    model_version: str = "v3.5-fast",
) -> dict[str, Any]:
    train_rows, holdout_rows = time_holdout(rows, days=days)
    split_mode = f"last_{int(days)}_days"
    if not holdout_rows:
        train_rows, holdout_rows = _fallback_holdout(rows)
        split_mode = "fraction_20pct_fallback"
    ordered_names = (
        ["tabpfn", *[name for name in names if name != "tabpfn"]]
        if "tabpfn" in names
        else list(names)
    )
    predictions = {
        name: pairs
        for name, pairs in collect_backend_holdout(
            train_rows,
            holdout_rows,
            ordered_names,
            model_path=model_path,
            model_version=model_version,
        ).items()
        if pairs
    }
    scores = {name: _scores(pairs) for name, pairs in predictions.items()}
    baseline = min(
        (name for name in scores if name != "tabpfn"),
        key=lambda name: float(scores[name]["log_loss"]),
        default=None,
    )
    report: dict[str, dict[str, Any]] = {}
    for name, pairs in predictions.items():
        comparison = _comparison_rows(pairs, predictions[baseline]) if baseline is not None else []
        if not comparison:
            comparison = [{"model_prob": p, "actual": a} for p, a, _ in pairs]
        report[name] = {
            **evaluate_holdout(comparison),
            "ci": bootstrap_delta_ci(comparison, n=resamples, seed=seed),
        }
    blend = _blend_entry(predictions, report, baseline, resamples, seed)
    if blend is not None:
        report["blend_top2"] = blend
    return {
        "days": int(days),
        "split_mode": split_mode,
        "rows": len(rows),
        "train_rows": len(train_rows),
        "holdout_rows": len(holdout_rows),
        "baseline": baseline,
        "report": report,
        "tabpfn_decision": tabpfn_decision(report),
        "blend_decision": blend_decision(report),
    }


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    try:
        return f"{float(value):.4f}"
    except (TypeError, ValueError):
        return str(value)


def render_report(payload: dict[str, Any]) -> str:
    lines = [
        f"Backend A/B on the time holdout: last {payload['days']} days "
        f"({payload['holdout_rows']}/{payload['rows']} rows, "
        f"split={payload.get('split_mode', 'n/a')}, baseline={payload['baseline'] or 'none'})",
        f"{'backend':<14}{'n':>6}{'log_loss':>10}{'brier':>9}{'d_logloss':>11}"
        f"{'ci_lo':>9}{'ci_hi':>9}",
    ]
    for name, entry in sorted(payload["report"].items()):
        ci = (entry.get("ci") or {}).get("delta_log_loss") or {}
        lines.append(
            f"{name:<14}{int(entry.get('n') or 0):>6}{_fmt(entry.get('log_loss')):>10}"
            f"{_fmt(entry.get('brier')):>9}{_fmt(entry.get('delta_log_loss')):>11}"
            f"{_fmt(ci.get('lo')):>9}{_fmt(ci.get('hi')):>9}"
        )
    tabpfn = payload["tabpfn_decision"]
    lines.append(
        f"TabPFN: {'ENABLE' if tabpfn['enable'] else 'keep disabled'} - {tabpfn['reason']}"
    )
    blend = payload["blend_decision"]
    lines.append(f"Backend pick: {blend['backend'] or 'none'} - {blend['reason']}")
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
    parser.add_argument(
        "--no-tabpfn",
        action="store_true",
        help="Exclude tabpfn from the A/B even when installed",
    )
    args = parser.parse_args()

    settings = Settings()
    days = settings.holdout_days if args.days is None else args.days
    checkpoint_dir = args.checkpoint_dir or settings.checkpoint_dir
    rows = load_checkpoint_rows(checkpoint_dir)
    names: list[BackendName] = available_backends()
    if args.no_tabpfn:
        names = [name for name in names if name != "tabpfn"]
    payload = build_report(
        rows,
        days,
        names,
        args.bootstrap,
        args.seed,
        model_path=settings.tabpfn_model_path,
        model_version=settings.tabpfn_model_version,
    )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print(render_report(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
