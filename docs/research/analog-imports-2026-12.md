# Analog imports (2026-12) — safe, Betdash-scoped

Purpose: record useful ideas borrowed from external analog projects without importing their domain assumptions. Betdash remains local-first tennis pre-match research only (no automated staking, no paid APIs, no financial advice).

## Imported / applied

- **Backtest sanity checklist** (docs): `docs/ops/backtest-sanity-checklist.md`.
  - Inspired by `Allencake/awesome-chatgpt-trading` backtesting pitfalls/checklist (MIT/CC BY 4.0 repo; ideas adapted, not copied verbatim).
  - Focus: leakage/look-ahead, OOS/walk-forward, odds realism, Brier/logloss/calibration/CLV, drawdown/exposure, reporting guardrails.

- **De-vig methods** (code): `src/betdash/markets/de_vig.py`.
  - Added `overround`, `proportional` alias, `fair_odds`, `power` (power-method de-vig), `shin` (Shin 1993 insider-z model), and `devig_probs(method=...)` dispatcher.
  - Inspired by `Dariojose-cmd/fair-odds-audit` (MIT, pure-Python reference) and common sportsbook de-vig literature. Implemented independently for Betdash API/style; no code copied.
  - Default remains proportional (`implied_probs` / `proportional`) to preserve existing behavior.

- **Consensus de-vig method hook** (code): `src/betdash/markets/consensus.py`.
  - `consensus_prob(..., method="proportional")` now supports selecting de-vig method while keeping default behavior.

- **CLV split diagnostic** (code): `src/betdash/backtest/clv.py`.
  - Added `clv_split(decision_odds, fair_prob_at_decision=..., fair_prob_at_close=..., closing_odds=...)` to separate total CLV into edge-at-decision vs market movement when fair probabilities are available.
  - Inspired by `Dariojose-cmd/fair-odds-audit` CLV split concept (MIT). Diagnostic only; no staking/automation.

## Considered but not imported as code

- Trading-agent execution/risk-manager systems (`TauricResearch/TradingAgents`, `virattt/ai-hedge-fund`, `jackson-cmd/risk-aware-trading-agents`, `awesome-chatgpt-trading/desk`): domain mismatch (equities/agents/orders) and conflicts with Betdash constraints. Only discipline concepts were kept as docs/checklist language.
- Full betting frameworks/backtest engines (`georgedouzas/sports-betting`, `penaltyblog`, `rqalpha`, `hikyuu`): useful architecture references, but too invasive to graft into Betdash now.
- CC BY-NC-SA data/model code (`buildoak/tennis-xgboost-autoresearch`): method ideas only; no code/data copied.

## Safety notes

- New de-vig/CLV functions are analytical only.
- No automated staking, no order execution, no paid APIs, no financial advice.
- Existing default consensus behavior preserved (proportional).
