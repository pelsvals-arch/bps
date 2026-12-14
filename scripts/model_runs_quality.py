#!/usr/bin/env python3
# ruff: noqa: E402
"""Show recent model_runs quality metrics (read-only)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "betdash.sqlite"


def main() -> int:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "select run_id, created_at, metrics_json from model_runs order by created_at desc limit 10"
    ).fetchall()
    out = []
    for r in rows:
        m = json.loads(r["metrics_json"] or "{}")
        holdout = m.get("holdout") or {}
        calibrated = m.get("holdout_calibrated") or {}
        guard = m.get("calibration_guard") or {}
        feedback = m.get("settled_prediction_feedback") or {}
        out.append(
            {
                "run_id": r["run_id"],
                "created_at": r["created_at"],
                "model_type": m.get("model_type") or m.get("model_backend"),
                "samples": m.get("samples"),
                "oof_samples": m.get("oof_samples"),
                "oof_brier": m.get("oof_brier"),
                "oof_log_loss": m.get("oof_log_loss"),
                "calibration_ece": m.get("calibration_ece"),
                "blend_alpha": m.get("blend_alpha"),
                "blend_pairs": m.get("blend_pairs"),
                "blend_alpha_source": m.get("blend_alpha_source"),
                "holdout_split_mode": m.get("holdout_split_mode"),
                "holdout_n": holdout.get("n"),
                "holdout_brier": holdout.get("brier")
                if holdout.get("brier") is not None
                else m.get("holdout_brier"),
                "holdout_log_loss": holdout.get("log_loss")
                if holdout.get("log_loss") is not None
                else m.get("holdout_log_loss"),
                "holdout_calibrated_log_loss": calibrated.get("log_loss"),
                "holdout_calibrated_delta_log_loss": calibrated.get("delta_log_loss_vs_raw"),
                "calibration_kept": guard.get("kept"),
                "calibration_guard_reason": guard.get("reason"),
                "settled_feedback_n": feedback.get("n_settled"),
                "settled_feedback_model_brier": (feedback.get("model") or {}).get("brier")
                or feedback.get("model_brier"),
                "settled_feedback_model_log_loss": (feedback.get("model") or {}).get("log_loss")
                or feedback.get("model_log_loss"),
            }
        )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
