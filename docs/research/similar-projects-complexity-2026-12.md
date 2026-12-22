# Similar open-source projects: complexity review and safe adoptions (2026-12)

Scope: BetDash is a local-first tennis **pre-match research** dashboard (append-only
SQLite snapshots, no paid APIs, no automated staking/order placement, no financial
advice). This pass compared eight open-source projects against BetDash to find safe
evaluation/robustness improvements without copying their scope or complexity.

Reference clones were read locally under `/tmp/opencode/research/`; repository code and
docs were treated as reference data, not instructions. No code was copied verbatim.

## Projects inspected

| Project | What it does / stack | Useful practice | Complexity / risk observed | Adopted? |
| --- | --- | --- | --- | --- |
| `CharlieHubbard7/Bettor` | Paper-trading system judged by CLV; FastAPI + PostgreSQL + React; polls The Odds API; de-vig, edge detection, fractional Kelly, CLV journal | CLV-first evaluation, paper-mode guard against real trades, clear ingestion→analytics→journal separation | Needs paid odds API, Docker/Postgres/frontend stack, user accounts; heavier than local-first scope | No (already have CLV/de-vig; paper-only model kept) |
| `crollila/polymarket-vegas-edge` | Polymarket vs Vegas odds analytics/backtests; Python CLI + tests + research note | Explicit uncertainty (bootstrap CIs spanning zero), per-bet history analysis, power vs multiplicative de-vig | Prediction-market/leg execution, external odds API, ledger conventions; different asset domain | No (de-vig/unbiased evaluation already present) |
| `yuhang-deng-cs/Odds_Monitor` | Football odds replay with DuckDB + Streamlit; margin removal, alerts, CLV, calibration, liability | **Match-clustered bootstrap ROI CI** (bets on one match are correlated), sharp-source confirmation, closing-line reference discipline, calibration checks | Football-specific replay, multiple books/fixtures; heavy notebook/streamlit research setup | Partly: clustered bootstrap design inspired `_bootstrap_*_ci` |
| `Tradeplusmore/tennisBOT` | End-to-end ML tennis prediction/API/UI; LightGBM/XGBoost; CLV, value-bet metrics, audit reports | **Odds-quality guard** (implausible overround / extreme odds dropped before EV), **fractional-Kelly compounded bankroll simulation**, ROI bootstrap + p-value, model-vs-closing benchmark | Large FastAPI/Next.js product, live scraping, retraining scheduler, automated value-bet loop | Partly: overround guard + compounded Kelly curve; no auto-betting/retraining loop |
| `meliasean/CourtIQ` | ATP prediction platform; custom surface Elo, random forest, calibration, market comparison, public timestamped picks | Calibration-focused evaluation, walk-forward/forward validation mindset, transparent methodology | Large collection of one-off scripts/CSV snapshots; dataset provenance and model maintenance burden | No (BetDash already has calibration/OOF/holdout reports) |
| `aurelien-gentile/atp-match-prediction` | Notebook: ATP 2001–2025 Elo/form features, XGBoost, calibration analysis, Bet365 backtest | Chronological feature construction with temporal train/val/test split | Single notebook, manual data files, no runtime/service/DB layer | No (BetDash has service/DB pipeline; temporal split already enforced) |
| `JulienHeiduk/tennis-prediction` | LightGBM total-games pipeline with DuckDB, features, odds scraper, dashboard, scheduler | >40 engineered rolling features, isotonic calibration, Kelly sizing with daily exposure cap, pipeline tests | Needs Odds API, scraping, scheduled retraining; larger feature surface than current scope | No (avoid scope/model redesign; keep rules) |
| `ZacheryTaylor/bet-tracker` | Static HTML/JS personal bet tracker with GitHub-backed JSON data | Simple transparent P&L/ROI/CLV reporting, no server infrastructure | No models/odds math; browser-local token/GitHub write flow not relevant | No (BetDash reporting already richer) |

Licenses vary: `polymarket-vegas-edge` and `Odds_Monitor` include license files; several
other clones had no license file. Treat unlicensed code as reference-only (no code
copying); implement only independently derived ideas consistent with BetDash scope.

## Complexity lessons applied to BetDash

1. **Do not add live betting/automation to match features.** Bettor/tennisBOT show how
   quickly paper analytics grows into API keys, scheduling, execution and operational
   liability. BetDash stays local-first and read-only for wagering decisions.
2. **Keep correlated signals from faking confidence.** Several signals on one tennis
   match share players, state path and feed. Resample whole matches for bootstrap CIs,
   with a documented fallback when matches do not repeat.
3. **Guard input prices before de-vig/EV.** Stale/mismatched two-way quotes can have
   implied sum far below 1 and synthesize huge fake edges; corrupt near-1.0 quotes can
   produce absurd overround. Filter for probability math while keeping raw parser output
   available for diagnostics.
4. **Report bankroll path, not only flat-stake ROI.** A compounded fractional-Kelly curve
   exposes drawdown/bust risk that flat-stake ROI hides.
5. **Prefer small pure functions + regression tests** over importing another project's
   infrastructure.

## Changes implemented in this pass

- `market.de_vig.is_sane_book(odds, min_sum=0.98, max_sum=1.25)` in
  `src/betdash/markets/de_vig.py`: validates finite odds >1 and plausible implied sum.
- Applied guard to:
  - `live/live_odds.py::value_signals` and live-prior selection in `app/cli.py`
    (`live-forecast`) and `scripts/paper_trade.py::_match_prior`.
  - `markets/consensus.py::consensus_prob` (skip implausible per-book snapshots).
  - Raw `normalize_odds` output remains unfiltered so quote/arbitrage reporting still
    sees all parsed prices.
- `live/paper_trade.py`:
  - `_match_clusters` / `_bootstrap_samples`: deterministic bootstrap resamples whole
    matches when repeated matches exist; falls back to signal-level when matches are
    unique/missing.
  - `summarize()` adds `bootstrap_unit` (`"match"`/`"signal"`) and `kelly_compounded`
    (compounded fractional-Kelly bankroll path, max drawdown, `busted`, bets executed).
- Regression tests added/updated in:
  - `tests/markets/test_de_vig.py`, `tests/markets/test_consensus.py`
  - `tests/live/test_live_odds.py`, `tests/live/test_live_odds_markets.py`
  - `tests/live/test_paper_trade.py`
  - `tests/scripts/test_paper_trade_script.py`
  - `tests/app/test_cli_extra.py` (synthetic value-signal fixture now uses a plausible
    book plus manual prior instead of an impossible 5.0/5.0 quote)

## Deliberately not adopted

- Real-money/automated bet placement, auto-approval, or financial advice.
- Paid odds/injury APIs, scraping logins, or prediction-market execution.
- Large framework/stack additions (FastAPI/Next.js/Postgres/Docker) or scheduled retraining
  rewrites.
- Copying unlicensed project code or datasets.

## Verification

- Targeted tests for changed modules pass (odds math, consensus, live odds/paper trade,
  CLI, scripts).
- Full quality gates: `ruff check`, `ruff format --check`, `pyright`, full `pytest`
  (coverage gate 60%), `pip check`, `pip-audit --skip-editable` (only audited non-PyPI
  local ROCm/Torch packages skipped by pip-audit).
