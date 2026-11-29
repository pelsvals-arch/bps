# Opportunity Feed Fallback Message Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the filtered-empty Opportunity feed message describe the unfiltered table that follows.

**Architecture:** `dashboard.py::_render_opportunity_feed` keeps its fallback table; only the info text changes. A renderer test captures `st.info` calls through the existing fake-Streamlit pattern.

**Tech Stack:** Python 3.12, pytest, Streamlit.

**Spec:** `docs/superpowers/specs/2026-11-29-opportunity-feed-fallback-design.md`

## Global Constraints

- Python `>=3.12,<3.13`
- Full pytest suite green
- TDD: watch the test fail before editing production code
- No schema, adapter, metric, dependency, `FEATURES_VERSION`, or GitHub changes
- Use contextual commits

## Review Focus

- A filtered-empty feed still shows an unfiltered sample; the message must say so
- The normal non-empty path must not gain a misleading message
- Existing renderer behavior and fallback table remain unchanged

---

### Task 1: Honest fallback message

**Files:**
- Modify: `src/betdash/app/dashboard.py`
- Test: `tests/app/test_dashboard_opportunity_feed.py` (create)

**Interfaces:**
- Consumes: `_render_opportunity_feed` with a fake `st`
- Produces: rewritten info text for the filtered-empty fallback state

- [ ] **Step 1: Write the failing test**

Add `test_filtered_empty_state_explains_unfiltered_fallback`. Build a fake `st` that records `info` calls, call `_render_opportunity_feed` with a non-empty source frame and filters that remove every row, and assert the info text mentions that filters produced no rows and that an unfiltered sample is shown.

- [ ] **Step 2: Run the test to verify it fails**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest -q tests/app/test_dashboard_opportunity_feed.py`
Expected: FAIL because the old message claims there are no markets.

- [ ] **Step 3: Rewrite the info text**

Change only the filtered-empty message in `src/betdash/app/dashboard.py::_render_opportunity_feed`.

- [ ] **Step 4: Verify**

Run the scoped test, then the full suite.
Expected: scoped PASS; full suite passes.

- [ ] **Step 5: Commit**

Commit with a contextual Conventional Commit message.
