# Bookmaker Market Label Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Normalize hundredth-scaled tennis total lines and show the concrete bookmaker offer evaluated by the model.

**Architecture:** Fix source line normalization in the JSON-family adapter, then derive a human-readable offer label in the dashboard from normalized market, line, outcome, and event participants. Raw machine fields remain unchanged.

**Tech Stack:** Python 3.12, pytest, Streamlit.

**Spec:** `docs/superpowers/specs/2026-11-29-bookmaker-market-label-design.md`

## Global Constraints

- Python `>=3.12,<3.13`.
- Full pytest suite green after every task.
- No schema, adapter-interface, FEATURES_VERSION, dependency, or GitHub changes.
- TDD: watch each new test fail before implementation.
- Contextual commits.

## Review Focus

- Hundredth-scaled `total_games` line `2250` must become `22.5`; decimal `22.5` must stay `22.5`.
- Handicap lines must not be rescaled.
- Offer labels must name the outcome and line in human terms, including unknown-market fallback.
- Dashboard table and chart must use the offer label.
- Existing raw `market` and `line` fields must stay available.

---

### Task 1: Normalize hundredth-scaled total lines

**Files:**
- Modify: `src/betdash/adapters/json_family.py`
- Test: `tests/adapters/test_json_family.py`

**Interfaces:**
- Consumes: `_map_factor(f_id: int, factor: dict, sport: str) -> tuple[str, str, float | None] | None`.
- Produces: same signature, normalized `total_games` line.

- [ ] **Step 1: Write failing tests**

Add tests for factor `1848` with `p=2250` → `('total_games','over',22.5)`, `p=22.5` → unchanged, and factor `927` with `p=-2.5` → unchanged.

- [ ] **Step 2: Run them and verify RED**

Run `pytest tests/adapters/test_json_family.py -q`. Expected: first test fails with line `2250`.

- [ ] **Step 3: Implement normalization**

In `_map_factor`, after canonical tennis aliases are applied, divide `line` by `100` only when `market == "total_games"` and `line >= 100`.

- [ ] **Step 4: Run tests and verify GREEN**

Run the scoped file, then the full suite. Expected: scoped green; full suite green.

- [ ] **Step 5: Commit**

`fix(adapters): normalize scaled total game lines`

### Task 2: Show concrete offers in Opportunity feed

**Files:**
- Modify: `src/betdash/app/dashboard.py`
- Test: `tests/app/test_dashboard_opportunity_feed.py`

**Interfaces:**
- Consumes: event participant ids and opportunity rows from `Dashboard.opportunity_feed()`.
- Produces: `offer` field plus renderer table/chart labels.

- [ ] **Step 1: Write failing tests**

Add a pure helper test for winner/total/handicap/unknown labels and a renderer test asserting `offer` is in the dataframe columns and chart label.

- [ ] **Step 2: Run them and verify RED**

Run `pytest tests/app/test_dashboard_opportunity_feed.py -q`. Expected: failures for missing helper/label.

- [ ] **Step 3: Implement the label**

Add `_offer_label(event, market, line, outcome)`; add `offer` to each opportunity row; use `offer` in `show_cols` and the chart label. Keep raw fields.

- [ ] **Step 4: Run tests and verify GREEN**

Run the scoped file, then the full suite. Expected: scoped green; full suite green.

- [ ] **Step 5: Commit**

`fix(dashboard): show concrete bookmaker offers`
