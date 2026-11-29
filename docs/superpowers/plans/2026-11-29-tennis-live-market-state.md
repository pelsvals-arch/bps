# Tennis Live Market State Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace generic live scores with tennis score structure and market states derived from the live score.

**Architecture:** Parse SofaScore `homeScore`/`awayScore` into sets, current-set games, points and completed sets, then derive four market-state labels. The dashboard renders those labels with an explicit caption that no bookmaker line or odds are present.

**Tech Stack:** Python 3.12, stdlib, pytest, Streamlit.

**Spec:** `docs/superpowers/specs/2026-11-29-tennis-live-market-state-design.md`

## Global Constraints

- Python `>=3.12,<3.13`.
- Full pytest suite green after each task.
- TDD: write and watch the failing test before production code.
- No schema, adapter, model, dependency or GitHub changes.
- No betting advice; market states are descriptive.

## Review Focus

- Sets are sets won, not generic points; current-set games come from the period matching the status.
- Match-winner and set-winner labels name the leading player only when there is a leader.
- Total-games state reports games played; game-handicap state reports the current-set game difference.
- Dashboard never implies a bookmaker line or odds.
- Missing/partial SofaScore score fields must not crash the live panel.

---

### Task 1: Parse tennis score and market states

**Files:**
- Modify: `src/betdash/live/sofascore.py`
- Test: `tests/live/test_sofascore.py`

**Interfaces:**
- Produces: live rows with `score` and `market_states` fields; old `home_score`/`away_score` fields removed.

- [ ] **Step 1:** Add failing tests for a sample event with `homeScore={"current":1,"period1":6,"period2":0,"point":"0"}`, `awayScore={"current":0,"period1":4,"period2":0,"point":"15"}` and status `2nd set`. Assert `sets=={"home":1,"away":0}`, `games=={"home":0,"away":0}`, `current_set==2`, `completed_sets[0]["score"]=="6:4"`, and `market_states` contains match-winner leader, current-set state, total games played and game handicap. Add a second test with empty score dictionaries asserting the row still has zero-valued score fields and non-empty market states.
- [ ] **Step 2:** Run `pytest tests/live/test_sofascore.py -q`; expect RED on missing fields.
- [ ] **Step 3:** Implement `_score_state(event)` and populate `score`/`market_states` in `_row`; derive current set from status text or available periods, with safe defaults for missing values.
- [ ] **Step 4:** Run scoped tests, then full suite; expect GREEN.
- [ ] **Step 5:** Commit `feat(live): expose tennis score and market states`.

### Task 2: Render market-aware live rows

**Files:**
- Modify: `src/betdash/app/dashboard.py`
- Test: new `tests/app/test_dashboard_live_scoreboard.py`

**Interfaces:**
- Consumes: live rows with `score` and `market_states`.

- [ ] **Step 1:** Add failing renderer test with fake `st` and a seeded row; assert caption says score-derived states are not bookmaker lines/odds and dataframe columns include `score_summary` and `market_states`.
- [ ] **Step 2:** Run the new test; expect RED.
- [ ] **Step 3:** Format `score_summary` from `score`, join `market_states` into a readable cell, and replace `home_score`/`away_score` columns.
- [ ] **Step 4:** Run scoped tests, then full suite; expect GREEN.
- [ ] **Step 5:** Commit `feat(dashboard): show tennis market states`.
