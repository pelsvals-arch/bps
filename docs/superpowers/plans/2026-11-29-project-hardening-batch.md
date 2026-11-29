# Project Hardening Batch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Address review/hardening items: unify CLI entrypoints with parity smoke tests, make `--check`/status non-mutating or document DB creation, add ruff+basic type-check in dev deps/CI, replace unstable `hash()` payload hash with stable sha256, gradually split large modules without behavior change, and close Flashscore adoption tail.

**Architecture:** Keep behavior stable and tests green after each task. Prefer small extractions and shims over rewrites. CLI unification should make `betdash.app.__main__` and `betdash.cli` delegate to one command surface; README/pyproject must agree. `Repository` should avoid mutating DB on read-only status/check paths where possible.

**Tech Stack:** Python 3.12, Typer/argparse, pytest, SQLite, ruff, pyright/mypy-light (basic), GitHub Actions.

---

## Task 1: Close Flashscore adoption tail

**Files:**
- Modify: `src/betdash/markets/consensus.py`
- Test: `tests/markets/test_consensus.py`
- Create/Keep: `docs/flashscore-repositories-2026-11-29.md`
- Keep: `docs/superpowers/plans/2026-11-29-flashscore-research-adoption.md`
- Keep: `docs/superpowers/specs/2026-11-29-flashscore-research-adoption-design.md`

- [ ] Ensure median consensus implementation is present and tested.
- [ ] Keep decision note with 4 repos, adopted/rejected, Apify rejection rationale.
- [ ] Run `python3 -m pytest tests/markets/test_consensus.py -q` and full suite.

## Task 2: Stable payload hash in collector

**Files:**
- Modify: `src/betdash/ingest/collector.py`
- Test: `tests/ingest/test_collector.py` (or add focused test)

- [ ] Replace `hash()` payload hash with deterministic `sha256` over canonicalized raw odds fields.
- [ ] Add regression test proving same input yields same hash across calls/process logic boundary (deterministic string).
- [ ] Run targeted tests and full suite.

## Task 3: Unify CLI/entrypoints + parity smoke tests

**Files:**
- Modify: `src/betdash/app/__main__.py`
- Modify: `src/betdash/cli.py`
- Modify: `pyproject.toml` (if needed)
- Modify: `README.md` (if needed)
- Test: `tests/app/test_app_cli_legacy.py`, add `tests/app/test_cli_parity.py` or similar

- [ ] Identify canonical CLI surface; make both entry modules delegate/shared implementation.
- [ ] Preserve legacy flags `--check --tray --no-autostart-dashboard --ingest-tennis --create-missing-events`.
- [ ] Preserve Typer subcommands used by tests/users (`signals`, `clv`, `refresh-closing`, `refresh-clv`, `bet`, `settle`, `pending`, `report`, `set-bankroll`, `check`, `tray` as applicable).
- [ ] Add smoke/parity tests invoking both entrypoints for key commands with monkeypatching.
- [ ] Run CLI tests and full suite.

## Task 4: Make --check/status non-mutating or document DB creation

**Files:**
- Modify: `src/betdash/db/repository.py` and/or CLI/status call sites
- Modify: `README.md`
- Test: add focused test for non-mutating check/status behavior

- [ ] Implement non-mutating status/read path (no schema creation/migration side effects) for `--check`; or if unsafe, document clearly. Prefer non-mutating.
- [ ] Ensure behavior is explicit and tested with temp db path that should not be created.
- [ ] Run targeted tests and full suite.

## Task 5: Add ruff + basic type-check in dev deps/CI

**Files:**
- Modify: `pyproject.toml`
- Create: `.github/workflows/ci.yml` (if absent) or update existing
- Modify/Add: config for ruff/pyright or mypy as appropriate

- [ ] Add dev dependencies and minimal configs.
- [ ] Add CI workflow running pytest and lint/type-check (basic, non-blocking only if necessary; prefer blocking for new checks on touched scope if feasible).
- [ ] Run tools locally where available.

## Task 6: Gradually split large modules without behavior change

**Files:**
- Modify: `src/betdash/db/repository.py`, `src/betdash/app/dashboard.py`, `src/betdash/models/trainer.py`
- Create: extracted helper modules/packages as needed
- Test: existing tests must pass; add no behavior changes

- [ ] Extract small cohesive units with import-preserving shims.
- [ ] Keep public APIs and test import paths working.
- [ ] Run full test suite after each extraction.

