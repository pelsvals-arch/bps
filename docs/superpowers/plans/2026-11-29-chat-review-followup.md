# Chat Review Followup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make settled metrics and dashboard labels honest, and stop storing meaningless line predictions when no line is available.

**Architecture:** Fix settled metrics semantics in `settled_metrics.py` (decision-time recency, coverage denominator, keep accuracy rows without odds), rename Backtest Lab cards, skip `line=None` line markets in `Trainer._generate_predictions`, and update release notes.

**Tech Stack:** Python `>=3.12,<3.13`, pytest, SQLite, Streamlit.

**Spec:** `docs/superpowers/specs/2026-11-29-chat-review-followup-design.md`

## Global Constraints

- Work in `.worktrees/impl` on branch `impl`; root checkout stays at `master`.
- Python `>=3.12,<3.13`; test command `env PYTHONPATH=src .venv/bin/python -m pytest -q`.
- Full suite must stay green after every task.
- Use TDD: write the failing test, watch it fail, implement minimally, watch it pass.
- No schema, adapter, `FEATURES_VERSION`, dependency, metric-model, or GitHub changes.
- Commit with `contextual-commits` action lines where decisions need recording.

## Review Focus

- Missing decimal odds must not erase accuracy rows; only flat-stake ROI is undefined for them.
- `coverage_settled` must use events with predictions as its denominator, not all canonical events.
- Recency must prefer `observed_at` (decision time), then `settled_at`, then `prediction_id`.
- Backtest Lab cards must read as descriptive all-sides numbers, not staking performance.
- A line market with `line=None` must not produce a stored `0.5/0.5` prediction.
- Every production `_build_metrics` call must pass real OOF rows so the dead `p1_prob` fallback stays unused.

---

### Task 1: Settled metric semantics

**Files:**
- Modify: `src/betdash/analytics/settled_metrics.py`
- Test: `tests/analytics/test_settled_metrics.py`

**Interfaces:**
- Consumes: settled rows from `prediction_outcomes` joined to `predictions`.
- Produces: `settled_prediction_report(repo) -> dict[str, Any]` with `priced_count`, corrected `coverage_settled`, and accuracy metrics that include rows without odds.

- [ ] **Step 1: Write failing tests**

Add three tests to `tests/analytics/test_settled_metrics.py`, using the existing raw-SQL `_seed()` pattern:
1. `test_recency_prefers_observed_at_over_settled_at` — two settled rows with the same `(event_uid, market, outcome, line)`; the row with newer `observed_at` has older `settled_at` and vice versa. Assert the record kept has the newer `observed_at` row's odds.
2. `test_coverage_denominator_counts_prediction_events` — two canonical events, predictions for only one. Assert `coverage_settled == 1.0`.
3. `test_missing_odds_keep_accuracy_rows_but_not_roi` — one row with odds 2.0 / actual 1 / model 0.7 / CLV 0.1 and one with odds NULL / actual 0 / model 0.4 / CLV 0.2. Assert `settled_count == 2`, `sample_count == 2`, `brier == pytest.approx(0.125)`, `hit_rate == 0.5`, `clv == pytest.approx(0.15)`, `clv_sample_count == 2`, `roi == pytest.approx(1.0)`, `priced_count == 1`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest -q tests/analytics/test_settled_metrics.py`
Expected: the three new assertions fail on the old recency, denominator, and whole-row skip.

- [ ] **Step 3: Implement the semantics**

In `settled_metrics.py`:
- Replace the coverage query with `SELECT COUNT(DISTINCT event_uid) FROM predictions`.
- Change `recency(row)` to `(observed_at, settled_at, prediction_id)`, with `datetime.min` fallback for each timestamp.
- Build `records` for every settled row (use `odds_decimal=1.0` as a neutral placeholder when odds are missing/non-finite), and `priced_records` only for finite odds.
- Call `metrics_all()` on a `BacktestReport` for `records` to get accuracy metrics, then override `roi`, `max_drawdown`, `profit_by_market`, `profit_by_league`, and `priced_count` from a second `metrics_all()` on `priced_records`. Keep `report` pointing at the all-records report so the table shows every settled row.
- Keep `settled_count`, `n_events`, `n_rows`, `source`, and `note` keys.

- [ ] **Step 4: Run tests to verify they pass**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest -q tests/analytics/test_settled_metrics.py`
Expected: all tests pass.

- [ ] **Step 5: Full suite and commit**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest -q`
Expected: full suite passes with the new count (474 + 3 = 477 tests).
Commit: `fix(analytics): make settled metrics semantically honest`.

### Task 2: Descriptive Backtest Lab labels

**Files:**
- Modify: `src/betdash/app/dashboard.py`
- Test: `tests/app/test_dashboard_backtest_lab.py`

**Interfaces:**
- Consumes: `summary` from `settled_prediction_report`.
- Produces: cards labeled so a reader cannot mistake all-sides descriptive numbers for staking performance.

- [ ] **Step 1: Write a failing test**

Add `test_render_uses_descriptive_all_sides_labels` to `tests/app/test_dashboard_backtest_lab.py`. Render a populated report with `_St` and `_Px`, then assert the metric labels include `All-sides P&L (descriptive)` and `Paired-outcome rate`, and do not include `ROI (flat stake)` or `Settled hit rate`.

- [ ] **Step 2: Run the test to verify it fails**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest -q tests/app/test_dashboard_backtest_lab.py::test_render_uses_descriptive_all_sides_labels`
Expected: FAIL because the old labels are present.

- [ ] **Step 3: Rename the cards**

In `_render_backtest_lab`, change the two `st.metric(...)` labels while retaining the existing help text and values. Keep the no-betting-execution disclaimer.

- [ ] **Step 4: Run tests to verify they pass**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest -q tests/app/test_dashboard_backtest_lab.py`
Expected: all tests pass.

- [ ] **Step 5: Full suite and commit**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest -q`
Expected: full suite passes (478 tests).
Commit: `fix(dashboard): label all-sides numbers honestly`.

### Task 3: Skip lineless markets and document fallback

**Files:**
- Modify: `src/betdash/models/trainer.py`
- Modify: `docs/RELEASE-1.0.md`
- Test: `tests/models/test_trainer_blend_feed.py`

**Interfaces:**
- Consumes: grouped snapshots in `Trainer._generate_predictions`.
- Produces: no `preds` rows for line markets whose resolved line is `None`; explicit release-note wording for the pure-market handicap fallback.

- [ ] **Step 1: Write a failing test**

Add `test_generate_predictions_skips_handicap_without_line` to `tests/models/test_trainer_blend_feed.py`, using the existing canonical-event and snapshot helpers. Seed a `match_winner` pair plus a `game_handicap` snapshot whose `line` is NULL. Call `_generate_predictions` and assert no returned prediction row has `market == "game_handicap"`.

- [ ] **Step 2: Run the test to verify it fails**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest -q tests/models/test_trainer_blend_feed.py::test_generate_predictions_skips_handicap_without_line`
Expected: FAIL because a `game_handicap` prediction with `line=None` is currently stored.

- [ ] **Step 3: Skip the market**

In the `for (market, line), outcomes in by_market.items():` loop, skip when `market` is in `LINE_MARKETS` and `line is None`. Leave `match_winner` unchanged.

- [ ] **Step 4: Verify source-level OOF usage**

Run: `grep -n "_build_metrics(" src/betdash/models/trainer.py`
Expected: every production call passes `oof_rows=...`; the legacy fallback remains only for direct callers. If any production call omits it, fix that call and add a test before proceeding.

- [ ] **Step 5: Update release notes**

In `docs/RELEASE-1.0.md`, state that line markets with no resolvable line are skipped, and that when a score distribution is unavailable handicap predictions fall back to pure de-vigged market odds without the removed 0.15 heuristic. Keep all existing limitations.

- [ ] **Step 6: Full suite and commit**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest -q`
Expected: full suite passes (479 tests).
Commit: `fix(trainer): skip line markets without a line and document fallback`.
