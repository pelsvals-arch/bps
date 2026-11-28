# Chat-review fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the confirmed contaminated match-winner prior, dead stake metric, and misleading settled-prediction ROI/hit-rate.

**Architecture:** Isolate snapshot price groups by market and line in `consensus_prob`; filter match-winner snapshots before pricing the model prior. Derive Kelly stakes from OOF rows with real market odds. Deduplicate settled predictions by latest row per event/market/outcome and label the aggregate as descriptive, not a strategy.

**Tech Stack:** Python 3.12, pytest, SQLite, existing Streamlit dashboard.

**Spec:** `docs/superpowers/specs/2026-11-29-chat-review-fixes-design.md`

## Global Constraints

- Work in `.worktrees/impl` on branch `impl`; do not amend earlier commits.
- Python `>=3.12,<3.13`; full pytest suite must stay green.
- TDD: failing test before implementation for every task.
- No schema, adapter, `FEATURES_VERSION`, dependency or GitHub changes.
- Commit with contextual-commits action lines.

## Review Focus

- Mixed-market snapshots must not contaminate the match-winner prior — Task 1 test `test_consensus_prob_isolates_market_and_line`.
- Winner snapshots must be filtered before `_market_p1_from_snapshots` — Task 1 test `test_generate_predictions_filters_match_winner_snaps`.
- `suggested_stake` must come from real OOF rows, not a nonexistent `p1_prob` key — Task 2 test `test_build_metrics_stake_uses_oof_odds`.
- Settled metrics must not count both sides and duplicate runs as independent bets — Task 3 test `test_settled_metrics_deduplicates_and_counts_events`.
- Dashboard must describe settled ROI/hit-rate as all saved sides, not a strategy — Task 3 test `test_render_backtest_lab_explains_settled_sides`.

---

### Task 1: Isolate market prior

**Files:**
- Modify: `src/betdash/markets/consensus.py`
- Modify: `src/betdash/models/trainer.py`
- Test: `tests/markets/test_consensus.py` (create if absent)
- Test: `tests/models/test_trainer_blend_feed.py`

**Interfaces:**
- Consumes: `consensus_prob(snapshots, outcome) -> tuple[float,int]`; `Trainer._market_p1_from_snapshots(snapshots, start_at)`.
- Produces: same signatures; `consensus_prob` groups internally by `(market, line_key, outcome)`.

- [ ] **Step 1: Write failing tests** — mixed winner/total snapshots; `line=None` winner filter in `_generate_predictions`.
- [ ] **Step 2: Run tests to verify RED.**
- [ ] **Step 3: Implement grouping and winner filter.**
- [ ] **Step 4: Run scoped and full suite GREEN.**
- [ ] **Step 5: Commit** `fix(markets): isolate consensus by market and line`.

### Task 2: Make stake metric real

**Files:**
- Modify: `src/betdash/models/trainer.py`
- Test: `tests/models/test_model_review_fixes.py`

**Interfaces:**
- Consumes: `oof_rows: list[tuple[float,int,dict]]` passed to `_build_metrics`.
- Produces: `suggested_stake > 0` when OOF rows have real `offered_odds` and coverage.

- [ ] **Step 1: Write failing test** using OOF rows without injected `p1_prob`.
- [ ] **Step 2: Run RED.**
- [ ] **Step 3: Compute stake from OOF rows.**
- [ ] **Step 4: Run scoped and full suite GREEN.**
- [ ] **Step 5: Commit** `fix(models): derive stakes from oof market odds`.

### Task 3: Honest settled report

**Files:**
- Modify: `src/betdash/analytics/settled_metrics.py`
- Modify: `src/betdash/app/dashboard.py`
- Test: `tests/analytics/test_settled_metrics.py`
- Test: `tests/app/test_dashboard_backtest_lab.py`

**Interfaces:**
- Consumes: settled prediction rows from SQLite.
- Produces: report with `settled_count`, `n_events`, `n_rows`, `coverage_settled`; dashboard help text.

- [ ] **Step 1: Write failing tests** for dedup/event count and dashboard explanation.
- [ ] **Step 2: Run RED.**
- [ ] **Step 3: Dedup rows, add event counts, add dashboard help/caption.**
- [ ] **Step 4: Run scoped and full suite GREEN.**
- [ ] **Step 5: Commit** `fix(analytics): make settled metrics descriptive and deduplicated`.
