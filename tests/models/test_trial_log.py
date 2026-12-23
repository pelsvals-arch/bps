from __future__ import annotations

import json

from betdash.models.trial_log import TRIAL_LOG_FILENAME, append_trial_record, trial_record

REPORT = {
    "created_at": "2026-12-22T01:42:05+00:00",
    "backend_type": "blend_top2",
    "blend_components": ["catboost", "hist_gb"],
    "blend_weight": 0.4,
    "backend_selection": {"selected": "blend_top2", "reason": "best_oof", "n": 1074},
    "backend_comparison": {
        "logreg": {"n": 1074, "brier": 0.23, "log_loss": 0.71},
        "hist_gb": {"n": 1074, "log_loss": 0.67, "simulation": {"roi": 0.01, "n": 50}},
    },
    "gate": "NO_GO",
    "gate_reasons": ["settled_clv_not_positive"],
    "rows": 2000,
    "oof_rows": 1474,
    "duration_seconds": 318.3,
    "peak_rss_kb": 12345,
    "errors": [],
    "metrics": {"samples": 100, "brier": 0.2, "log_loss": 0.6, "edge_verdict": {"gate": "NO_GO"}},
}


def test_trial_record_is_compact():
    record = trial_record(REPORT)
    assert record["backend_type"] == "blend_top2"
    assert record["selection"]["selected"] == "blend_top2"
    assert record["gate"] == "NO_GO"
    assert record["comparison"]["hist_gb"]["sim_roi"] == 0.01
    assert record["metrics"]["log_loss"] == 0.6
    assert record["errors"] == 0


def test_append_trial_record_appends_jsonl_lines(tmp_path):
    path = append_trial_record(tmp_path, REPORT)
    assert path == tmp_path / TRIAL_LOG_FILENAME
    append_trial_record(tmp_path, REPORT)
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["gate"] == "NO_GO"


def test_append_trial_record_skips_non_report(tmp_path):
    assert append_trial_record(tmp_path, {"ok": True}) is None
    assert not (tmp_path / TRIAL_LOG_FILENAME).exists()
