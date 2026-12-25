# Matched-subset Betting-training Gate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Produce an honest, temporal, match-clustered GO/NO_GO report for pre-match match-winner betting training.

**Architecture:** Add a pure matched-subset builder and gate in `analytics/`, reuse existing repository, market-sanity, holdout bootstrap and edge-gate primitives, then expose it through CLI/maintenance/API diagnostics.

**Tech Stack:** Python 3.14, SQLite, pytest, ruff, pyright.

**Spec:** `docs/superpowers/specs/2026-12-24-matched-subset-betting-training.md`

## Global Constraints

- Python >=3.14,<3.15; no dependencies outside uv.lock.
- Pre-match match-winner only.
- No real-money staking, no API, no deployment of GO model.
- NO_GO default; GO_CANDIDATE only after all quality gates pass.
- Existing historical settled report remains, explicitly not a GO source.
- Temporal split, 4h embargo where OOF applies, match-clustered bootstrap.

## Review Focus

- Incomplete p1/p2 pairs must be excluded and counted, not half-scored.
- Ambiguous/future leakage must not enter matched set.
- Market coverage<2 or implausible odds must exclude the pair and report reason.
- Same-match p1/p2 rows must bootstrap as one event cluster.
- Empty/small matched sample must return NO_GO, never GO_CANDIDATE.

---

### Task 1: Matched-subset builder and exclusion reasons

**Files:**
- Create: `src/betdash/analytics/matched_subset.py`
- Test: `tests/analytics/test_matched_subset.py`

**Interfaces:**
- Produces:
  - `MatchedSubsetError(RuntimeError)`
  - `build_matched_subset(repo: Any, *, holdout_days: int = 60) -> dict[str, Any]`
  - Return keys: `rows`, `matched_matches`, `matched_pairs`, `excluded_by_reason`, `holdout_start_at`

- [x] **Step 1: Write failing tests** in `tests/analytics/test_matched_subset.py`:
  - complete p1/p2 pair with same event, same settlement link, coverage=2, sane odds, pre-start observation, and coverage/closing timestamps returns 1 match/2 rows.
  - incomplete p1 row excluded `incomplete_pair`.
  - missing/unknown result link excluded `no_result_link`.
  - duplicate ambiguous links excluded `ambiguous_link`.
  - future or observed-at-start-ordering excluded `future_leakage` or `not_pre_match`.
  - coverage=1 and implausible odds excluded by respective reason.
- [x] **Step 2: Run tests, confirm fail**: `PYTHONPATH=src .venv/bin/pytest tests/analytics/test_matched_subset.py -q --no-cov`.
- [x] **Step 3: Implement builder** in `src/betdash/analytics/matched_subset.py`:
  - Query canonical events, linked results, predictions and existing snapshot sidecars via Repository read-only connection.
  - Group p1/p2 rows by event UID and require exactly 2 outcome sides.
  - Validate pair odds through `is_sane_book` and require coverage >=2.
  - Validate observed timestamp `< event_start_at`.
  - Verify exactly one prediction-result link (confidence >0) and settled actual for both rows.
  - Return named exclusion counters and deterministic sorted rows.
- [x] **Step 4: Run tests**, expect PASS.
- [x] **Step 5: Commit** matched-subset builder/test.

### Task 2: Match-clustered temporal bootstrap and gate

**Files:**
- Create: `src/betdash/analytics/betting_training.py`
- Modify: `src/betdash/analytics/edge_gate.py`
- Test: `tests/analytics/test_betting_training.py`, `tests/analytics/test_edge_gate.py`

**Interfaces:**
- `matched_subset_report(repo: Any, *, holdout_days: int = 60) -> dict[str, Any]`
- `betting_training_gate(report: Mapping[str, Any]) -> dict[str, Any]`
- Return key `gate` is `GO_CANDIDATE` or `NO_GO`.

- [x] **Step 1: Add failing tests**:
  - 500 matches/1000 pairs with model better and cluster CI lo>0, CLV positive n>=30 => GO_CANDIDATE.
  - 499 matches => NO_GO `matched_matches_below_minimum`.
  - 1000 pairs but 500? minimum cluster count 100? Use 99 distinct matches => `matched_match_clusters_below_minimum`.
  - bootstrap interval crossing zero => `bootstrap_ci_does_not_exclude_zero`.
  - duplicate p1/p2 rows from same event reduce to one cluster.
  - market coverage<2/CLV negative/small => respective reasons.
- [x] **Step 2: Run tests red**.
- [x] **Step 3: Implement report**:
  - Call builder, time-sort, split last holdout_days.
  - Reuse `evaluate_holdout` and `bootstrap_delta_ci` but pin cluster by event_uid.
  - Require distinct cluster count >=100 and matched matches >=500, matched pairs >=1000.
  - Reuse `summarize_clv` via existing `edge_gate_payload` but add subset sample floors and reasons.
- [x] **Step 4: Run tests green**.
- [x] **Step 5: Commit** report/gate.

### Task 3: CLI and read-only API exposure

**Files:**
- Modify: `src/betdash/app/cli.py`
- Modify: `src/betdash/app/api.py`
- Test: `tests/app/test_cli_maintenance_cmds.py`, `tests/app/test_api.py`

**Interfaces:**
- CLI `betting-training` prints JSON report and exits 0 for NO_GO/GO_CANDIDATE (diagnostic, not trade command).
- API `/betting-training` optional `db_path`, optional `holdout_days=60` with FastAPI limits 7..365.

- [x] **Step 1: Add failing tests**:
  - CLI command exists and prints `gate`, `matched_matches`, `gate_reasons`.
  - API endpoint validates holdout_days >365 and reports result for seeded repo.
- [x] **Step 2: Run tests red**.
- [x] **Step 3: Implement** pure delegation, no mutation/staking.
- [x] **Step 4: Run tests green**.
- [x] **Step 5: Commit** diagnostics.

### Task 4: Live report and maintenance integration

**Files:**
- Modify: `src/betdash/app/maintenance.py`
- Modify: `src/betdash/models/trainer.py`
- Modify: `docs/ops/model-backends.md`
- Test: touched module tests

- [x] **Step 1: Add failing tests** for maintenance report includes `betting_training_gate` and `_light`/heavy report never promotes GO on matched subset below minimum.
- [x] **Step 2: Run red**.
- [x] **Step 3: Implement** report write without changing current model selection or artifact format; gate advisory only.
- [x] **Step 4: Run full gates**: `make lint`, `make format-check`, `make typecheck`, `make test`, `make audit`, `make doctor`.
- [x] **Step 5: Commit** integration/docs.

### Task 5: Run real matched-subset report and report NO_GO/GO evidence

- [x] **Step 1: Run** `PYTHONPATH=src .venv/bin/python -m betdash.app betting-training --holdout-days 60`.
- [x] **Step 2: Run same report through API?` optional smoke.
- [x] **Step 3: Record exact matched matches/pairs/excluded reasons/gate in final response.
- [x] **Step 4: Commit plan/spec status only if no code changes.
