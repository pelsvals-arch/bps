# Tools improving Betdash (researched + applied where safe)

Scope: Betdash is a local-first tennis pre-match research dashboard (no automated staking, no paid APIs, no financial advice). Tools below are selected to improve reliability, evaluation quality, and developer workflow without changing that scope.

## Applied in this session (safe imports)

- `docs/ops/backtest-sanity-checklist.md` — backtest/model sanity checklist (adapted from `Allencake/awesome-chatgpt-trading` pitfalls/checklist ideas; no auto-staking/advice).
- `src/betdash/markets/de_vig.py` — added `overround`, `proportional`, `fair_odds`, `power`, `shin`, `devig_probs(method=...)` (independently implemented; inspired by `Dariojose-cmd/fair-odds-audit` MIT reference and de-vig literature). Default stays proportional.
- `src/betdash/markets/consensus.py` — `consensus_prob(..., method="proportional")` supports method selection while preserving default.
- `src/betdash/backtest/clv.py` — `clv_split(...)` diagnostic for edge-at-decision vs market movement.
- Tests added/updated for the above; targeted run: `41->45 passed` (see command evidence in session).

## Recommended dev/quality tools (already compatible)

Already configured by project:
- `ruff` (lint + format) — fast style/bug checks.
  ` .venv/bin/ruff check src tests`
- `pyright` — type checking.
  ` .venv/bin/pyright`
- `pytest` + `pytest-cov` — tests/coverage gate (project uses high coverage).
  `PYTHONPATH=src .venv/bin/python -m pytest -q`
- `pre-commit` (`.pre-commit-config.yaml` present) — run gates before commit.
  `.venv/bin/pre-commit run --all-files`
- GitHub Actions CI (`.github/workflows/ci.yml`) — Python 3.12–3.14.

Useful to run locally before model/backtest changes:
- `PYTHONPATH=src .venv/bin/python -m pytest -q -o addopts= tests/markets tests/backtest`
- `PYTHONPATH=src .venv/bin/python -m pytest -q` (full, heavy)
- `git diff --check`

## External tools/projects worth using as references

### Odds math / calibration / CLV (high fit)
- `Dariojose-cmd/fair-odds-audit` (MIT, Python) — Shin/proportional devig, fair odds, EV/CLV split, calibration audit. Good reference for pure-math utilities.
- `zakariae-boui/value-betting-scanner` (MIT, Python) — CLV-first ledger, no-vig sharp reference, scan cadence/cooldown ideas. Use as reference only (no auto betting).
- `mberk/sharpbets` (MIT, Python/Numpy) — Kelly/EV/CLV/implied odds math reference; useful formulas, but **do not** import auto-betting parts.
- `octosport/octopy` (MIT, Python) — no-vig/fair odds/kelly/overround utilities reference.

### Tennis modeling / evaluation (medium fit)
- `hikmatazimzade/tennis-ai` — end-to-end tennis prediction project reference (feature/model pipeline ideas).
- `BrandoPolistirolo/Tennis-Betting-ML` — tennis ML/backtest ideas; validate against Betdash walk-forward/no-leakage rules.
- `buildoak/tennis-xgboost-autoresearch` — strong evaluation discipline: immutable holdout/gate, temporal split, anti-gaming, JSONL logs. **License note:** code/data includes CC BY-NC-SA elements; use as method inspiration only, do not copy restricted code/data.

### Agent/trading frameworks (low fit, concept-only)
- `Allencake/awesome-chatgpt-trading` — backtest pitfalls/checklist/prompts; no execution integration.
- `TauricResearch/TradingAgents`, `virattt/ai-hedge-fund`, `jackson-cmd/risk-aware-trading-agents` — multi-agent/risk-gate ideas. Domain mismatch and conflicts with no-auto-staking/no-advice; concepts only.

## Candidate next safe improvements

- Add an optional backtest report field using `clv_split` aggregates (diagnostic only).
- Expose `devig_probs/fair_odds/power/shin` in a small internal docs page for market math.
- Add a CLI command to print backtest sanity checklist / run a static "leakage guard" audit report (no model changes).
- Consider `hypothesis` for property tests on odds math (invariants: probs sum to 1, odds round-trip, monotonicity) — dev-only dependency.
- Consider `uv` for faster reproducible env management (tooling only; does not change runtime product scope).

## Safety constraints (must keep)

- No automated staking/order placement.
- No paid APIs.
- No financial advice.
- Preserve walk-forward/no-lookahead evaluation and canonical SQLite as source of truth.
