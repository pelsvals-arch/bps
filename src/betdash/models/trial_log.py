"""Append-only log of maintenance model-selection attempts (trial log).

The plan freezes model selection: every maintenance run records what was tried,
which backend was picked, the evidence and the gate verdict. Keeping the
history in one JSONL file makes regressions visible and stops silent churn.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

TRIAL_LOG_FILENAME = "model_trials.jsonl"


def _compact_metrics(metrics: Any) -> dict[str, Any]:
    if not isinstance(metrics, Mapping):
        return {}
    summary = metrics.get("summary") if isinstance(metrics.get("summary"), Mapping) else metrics
    keys = (
        "n",
        "samples",
        "brier",
        "log_loss",
        "hit_rate",
        "market_log_loss",
        "delta_log_loss",
        "model_log_loss",
    )
    out: dict[str, Any] = {}
    for key in keys:
        value = summary.get(key) if isinstance(summary, Mapping) else None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out[key] = value
    verdict = metrics.get("edge_verdict")
    if isinstance(verdict, Mapping):
        out["edge_verdict"] = {
            key: verdict.get(key) for key in ("gate", "edge_net", "n", "reason") if key in verdict
        }
    return out


def trial_record(report: Mapping[str, Any]) -> dict[str, Any]:
    """Build one compact trial-log record from a maintenance report."""
    selection = report.get("backend_selection")
    if not isinstance(selection, Mapping):
        selection = {}
    comparison = report.get("backend_comparison")
    comparison_r: dict[str, Any] = {}
    if isinstance(comparison, Mapping):
        for name, scores in comparison.items():
            if not isinstance(scores, Mapping):
                continue
            entry: dict[str, Any] = {}
            for key in ("n", "log_loss", "brier"):
                value = scores.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    entry[key] = value
            sim = scores.get("simulation")
            if isinstance(sim, Mapping):
                for key in ("roi", "n", "hit_rate"):
                    value = sim.get(key)
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        entry[f"sim_{key}"] = value
            comparison_r[str(name)] = entry
    return {
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "created_at": report.get("created_at"),
        "backend_type": report.get("backend_type"),
        "blend_components": report.get("blend_components"),
        "blend_weight": report.get("blend_weight"),
        "selection": dict(selection),
        "gate": report.get("gate"),
        "gate_reasons": list(report.get("gate_reasons") or []),
        "rows": report.get("rows"),
        "oof_rows": report.get("oof_rows"),
        "duration_seconds": report.get("duration_seconds"),
        "peak_rss_kb": report.get("peak_rss_kb"),
        "errors": len(report.get("errors") or []),
        "comparison": comparison_r,
        "metrics": _compact_metrics(report.get("metrics")),
    }


def append_trial_record(
    checkpoint_dir: str | Path,
    report: Mapping[str, Any],
    *,
    path: str | Path | None = None,
) -> Path | None:
    """Append one trial record for a real maintenance report; never raise."""
    if not isinstance(report, Mapping) or not report.get("created_at"):
        return None
    target = Path(path) if path is not None else Path(checkpoint_dir) / TRIAL_LOG_FILENAME
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(trial_record(report), ensure_ascii=False, sort_keys=True, default=str)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return target
    except Exception:  # noqa: BLE001 - logging must not fail the maintenance run
        logger.warning("could not append model trial record to %s", target, exc_info=True)
        return None
