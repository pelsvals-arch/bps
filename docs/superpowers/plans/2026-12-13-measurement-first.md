# Measurement-First Quality Program (Track A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make BetDash's own evaluation trustworthy: honest walk-forward, self-describing holdout, de-vigged market benchmark, and a settlement funnel with named skip reasons.

**Architecture:** Pure analytics changes in `models/` and `analytics/`, no schema changes. New behavior is pinned by unit tests and stays inside the existing 100 % coverage gate.

**Tech Stack:** Python 3.14, SQLite, scikit-learn, pytest, ruff.

**Spec:** `docs/superpowers/specs/2026-12-13-measurement-first-design.md`

## Global Constraints

- `ruff check src tests` clean; `PYTHONPATH=src .venv/bin/python -m pytest -q` green; 100 % coverage gate.
- No new runtime dependencies; no destructive DB migrations; prediction schema unchanged.
- All splits are time-ordered; no random shuffling of temporal rows.
- Backwards compatibility: existing report keys keep their types and meaning.

## Review Focus

- A fold with exactly `min_train_rows` rows must train (boundary), not be skipped.
- OOF cache must stay valid when warm-up skips early folds and rows are appended later.
- `features.build_features` must still return `market_p1_consensus = 0.5` for one-leg or unparseable odds.
- Settlement reasons must not change which rows settle, only report why others do not.
- Consuming a report without `skipped_by_reason` (old checkpoint) must not crash.

---

### Task 1: Walk-forward warm-up

**Files:**
- Modify: `src/betdash/models/trainer_helpers.py:71-90`
- Modify: `src/betdash/models/trainer.py` (constant near line 166, call near line 1472)
- Test: `tests/models/test_trainer_helpers.py`, `tests/models/test_point_in_time.py`, `tests/models/test_trainer.py`

**Interfaces:**
- Produces: `walk_forward_windows(rows, window, embargo, row_time, *, min_train_rows: int = 0)`.
- Produces: `MIN_OOF_TRAIN_ROWS = 500` in `betdash.models.trainer`.

- [x] **Step 1: Write the failing test** in `tests/models/test_trainer_helpers.py`: 30 rows one day apart, `window=5`, `min_train_rows=20`; assert the first yielded test row is index 20 and each train list has at least 20 rows.
- [x] **Step 2: Run it** — `pytest tests/models/test_trainer_helpers.py -q` → FAIL (unexpected kwarg).
- [x] **Step 3: Implement** the keyword-only parameter; skip a fold when `len(train_rows) < min_train_rows` after embargo filtering. In `Trainer._walk_forward_oof_rows`, pass `min_train_rows=MIN_OOF_TRAIN_ROWS`. Add `oof_min_train_rows` to metrics.
- [x] **Step 4: Run** the helper, point-in-time and trainer OOF tests → PASS.
- [x] **Step 5: Commit** `feat: warm up walk-forward folds with 500 training rows`.

### Task 2: Self-describing holdout

**Files:**
- Modify: `src/betdash/models/trainer.py:1640-1660`
- Test: `tests/models/test_trainer_holdout.py`

**Interfaces:**
- Produces metrics keys: `holdout_split_mode` (`last_N_days` or `fraction_20pct_time_ordered`), `holdout_days_effective`, `holdout_span_days`, `holdout_start_at`.

- [x] **Step 1: Write the failing test**: 20 rows over 10 days, `holdout_days=60` → mode is `fraction_20pct_time_ordered`, `holdout_days_effective` is 2 (20 % of 10 days), `holdout_span_days == 10`, `holdout_start_at` equals the 17th row's start.
- [x] **Step 2: Run it** → FAIL (current mode string and keys absent).
- [x] **Step 3: Implement** the metric fields; keep 80/20 time-ordered slice logic unchanged.
- [x] **Step 4: Run** `tests/models/test_trainer_holdout.py tests/models/test_metrics_persistence.py` → PASS.
- [x] **Step 5: Commit** `feat: describe holdout split and span in metrics`.

### Task 3: De-vigged consensus market feature

**Files:**
- Modify: `src/betdash/models/features.py:520-580`
- Modify: `src/betdash/models/trainer.py:105` (`FEATURES_VERSION`)
- Test: `tests/models/test_features_extra.py`, `tests/test_features_version.py`

**Interfaces:**
- Consumes: `betdash.markets.consensus.consensus_prob(snapshots, "p1")`.
- Produces: `market_p1_consensus` from the median of per-book de-vigged p1 probabilities; best-price fallback only when coverage is 0.

- [x] **Step 1: Write the failing test**: two books, one quotes 1.5/3.0 (p1 0.667), the other 1.5/2.0 (p1 0.571); assert feature is `≈0.619` (median) and strictly below the old best-price value `≈0.667`.
- [x] **Step 2: Run it** → FAIL.
- [x] **Step 3: Implement** by building `Snapshot` rows (needs `line` in the SELECT) and calling `consensus_prob`; fall back to existing normalization when coverage is 0. Bump `FEATURES_VERSION` to `baseline-v3`.
- [x] **Step 4: Run** `tests/models/test_features_extra.py tests/models/test_baseline.py tests/test_features_version.py` → PASS.
- [x] **Step 5: Commit** `feat: use de-vigged consensus as market feature`.

### Task 4: Settlement funnel reasons

**Files:**
- Modify: `src/betdash/analytics/prediction_outcomes.py:134-225`
- Modify: `src/betdash/analytics/forecast_quality.py:98-125`
- Test: `tests/analytics/test_prediction_outcomes.py`

**Interfaces:**
- Produces `backfill_prediction_outcomes(...)` report: `{"settled": int, "skipped": int, "skipped_by_reason": dict[str, int], "skipped_by_market": dict[str, int]}`.
- Reasons: `no_result`, `bad_participants`, `pair_mismatch`, `unknown_winner`, `unreliable_score`, `unsupported_market`, `push`, `invalid_probability`.

- [x] **Step 1: Write failing tests**: one prediction with no result → `skipped_by_reason["no_result"] == 1`; one retirement on `total_games` → `unreliable_score`; one unsupported `set_handicap` → `unsupported_market`.
- [x] **Step 2: Run them** → FAIL (KeyError).
- [x] **Step 3: Implement** reason tracking inside the existing loop; settlement decisions unchanged.
- [x] **Step 4: Run** the whole `tests/analytics/test_prediction_outcomes.py` → PASS.
- [x] **Step 5: Commit** `feat: report settlement skip reasons`.

### Task 5: Report surface for coverage

**Files:**
- Modify: `src/betdash/analytics/forecast_quality.py` return payload
- Test: `tests/analytics/test_forecast_quality.py`

**Interfaces:**
- Produces `report["coverage"] = {"by_market": {...}, "links": ..., "settlement": ...}` with n_predictions, n_settled, settle_rate, clv_n, clv_avg per market.

- [x] **Step 1: Write the failing test**: two match_winner predictions, one settled with clv −0.02 → `coverage["by_market"]["match_winner"]["settle_rate"] == 0.5`, `clv_avg == -0.02`.
- [x] **Step 2: Run it** → FAIL.
- [x] **Step 3: Implement** the aggregation from `predictions` + `prediction_outcomes`.
- [x] **Step 4: Run** `tests/analytics/test_forecast_quality.py tests/app/test_dashboard_forecast_quality.py` → PASS.
- [x] **Step 5: Commit** `feat: expose per-market settlement and CLV coverage`.

### Task 6: Full gate and maintenance smoke run

- [x] **Step 1:** `ruff check src tests` → clean.
- [x] **Step 2:** `PYTHONPATH=src .venv/bin/python -m pytest -q` → green.
- [x] **Step 3:** `PYTHONPATH=src .venv/bin/python -m betdash.app report` on the real DB → inspect new coverage block, write a short note to `HANDOFF.md`.
- [x] **Step 4:** Commit all task commits are on `feat/worker-24-7-split` (no push).
