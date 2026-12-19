# How similar projects and professionals work (study) — takeaways for Betdash

Scope: tennis pre-match research, local-first, no automated staking, no paid APIs, no financial advice. This note summarizes practices observed in similar projects/resources and maps them to Betdash.

## Sources inspected (evidence)

- `Allencake/awesome-chatgpt-trading` backtesting pitfalls/checklist (MIT) — leakage/survivorship/costs/data snooping/OOS/risk controls.
- `Dariojose-cmd/fair-odds-audit` (MIT) — fair odds/proportional+Shin devig, CLV split (edge at decision vs market movement), calibration audit.
- `zakariae-boui/value-betting-scanner` (MIT) — CLV-first logging, de-vig reference, EV sanity filters, no blind trust in ROI.
- `georgedouzas/sports-betting` (MIT) — data loader / backtesting architecture separation.
- `mcekovic/tennis-crystal-ball` (Apache-2.0 code; algorithms/content CC BY-NC-SA) — Elo variants, match prediction workflow, data/DB architecture reference.
- `Tennismylife/TML-Database` — tennis match schema and data-quality caution; usage restrictions noted.
- `tennis-data.co.uk` — historical tennis results+odds dataset schema/notes (private-use terms).
- `ianalloway/awesome-sports-betting` curated list — ecosystem map (odds APIs/datasets/models/CLV/bankroll cautions).

## Practices used by strong projects/professionals

1. **No look-ahead / leakage discipline**
   - Features only from information available at decision time.
   - Walk-forward/temporal splits, not random splits.
   - Strict train/OOS separation; avoid tuning on full dataset.
   - Betdash mapping: keep `BacktestEngine` walk-forward/embargo; checklist added (`docs/ops/backtest-sanity-checklist.md`).

2. **Market benchmark first (de-vig), not raw odds**
   - Convert odds to implied probs and remove overround before comparing model vs market.
   - Use multiple de-vig methods when needed (proportional/power/Shin) but keep defaults stable.
   - Betdash mapping: `devig_probs/proportional/power/shin/fair_odds` in `src/betdash/markets/de_vig.py`; `consensus_prob(..., method=...)` hook.

3. **CLV as quality signal, not profit promise**
   - Track closing line value; separate edge-at-decision from market movement when possible.
   - Treat CLV as diagnostic; small samples are noisy.
   - Betdash mapping: `compute_clv`/`clv_report` existing; added `clv_split` diagnostic.

4. **Proper scoring/calibration over hit-rate**
   - Brier/log loss, calibration bins, reliability, sliced by market/odds bucket/time.
   - Betdash mapping: already in `backtest/metrics.py`; reinforced by checklist.

5. **Risk/reporting guardrails**
   - No "guaranteed profit" claims; include drawdown/exposure/realism.
   - No automated staking/order execution in research tools.
   - Betdash mapping: explicit in docs/checklist and code scope.

6. **Reproducibility and data quality**
   - Immutable evaluation mindset (fixed holdout/gates), data validation, source/lineage tracking.
   - Betdash mapping: canonical append-only SQLite, model artifact/versioning, quality gates; candidate next: pandera/pydantic validation + DuckDB/Parquet exports.

## Improvements applied now (safe)

- Added de-vig methods (proportional/power/Shin) and method hook in consensus.
- Added CLV split diagnostic.
- Added backtest sanity checklist and linked from quality gates.
- Added invariant/property-style tests for odds math (`tests/markets/test_de_vig_invariants.py`) without adding dependencies.
- Added research catalogs: external resources, tool catalog, analog import record.

## Not applied (intentional)

- Auto-betting/staking/Kelly execution, paid APIs, financial advice.
- Copying restricted code/data (e.g. CC BY-NC-SA algorithm/data content, tennis-data private-use restrictions).
