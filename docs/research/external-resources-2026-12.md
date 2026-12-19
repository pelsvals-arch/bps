# External resources for Betdash improvement (research, 2026-12)

Scope: local-first tennis pre-match research dashboard (no automated staking, no paid APIs, no financial advice). This document lists external **articles/papers, repositories, example projects, databases/datasets, AI models, and backends/tools** that can improve Betdash. Items are marked by fit and license/usage caution.

Evidence sources inspected during this research:
- GitHub repos (API/README): `mcekovic/tennis-crystal-ball`, `Tennismylife/TML-Database`, `georgedouzas/sports-betting`, `octosport/octopy`, `openfootball/football.json`, `footballcsv/england`, `hikmatazimzade/tennis-ai`.
- Curated list: `ianalloway/awesome-sports-betting` (raw README fetched).
- Datasets pages: `tennis-data.co.uk/notes.txt`, `tennis-data.co.uk/alldata.php` (fetched).

## 1) Databases / datasets

### High fit (tennis)
- **tennis-data.co.uk (ATP/WTA results + historical betting odds, 2000/2001..2026)** — XLS/XLSX by season; includes match results, ranks/points, scores, bookmaker odds (B365/Pinnacle/Avg/Max etc.).
  URL: http://www.tennis-data.co.uk/alldata.php  Notes: http://www.tennis-data.co.uk/notes.txt
  Use for: backtesting calibration/CLV methods, sanity checks, feature prototyping.
  Caution: site states spreadsheet data copyright; “intended for private individuals only, not commercial or data training products using automated bots/scrapers/AI”. Respect terms.

- **Tennismylife TML-Database (ATP matches, live-updated on website; historical repo reference)** — rich ATP match schema (IDs, ranks, score, serve stats, etc.).
  Repo: https://github.com/Tennismylife/TML-Database (86★, license not declared in repo metadata)
  Live DB: https://stats.tennismylife.org/tennis-match-database
  Use for: historical match features, player IDs, serve/return stats.
  Caution: README states non-commercial/research terms; commercial model/use requires permission; third-party rights may apply. Verify before import.

- **Tennis Abstract / Sackmann ecosystem (reference)** — widely used tennis results/Elo data (Jeff Sackmann historical repos were referenced by multiple projects; direct repo fetch returned 404 during this check).
  URLs: https://www.tennisabstract.com/ (from awesome list), Sackmann lineage referenced by `tennis-crystal-ball` and TML README.
  Use for: naming conventions, Elo/serve stats ideas, validation cross-checks.
  Caution: verify current repo/license/location before use.

- **Ultimate Tennis Statistics DB (PostgreSQL dump/image concept)** — `mcekovic/tennis-crystal-ball` provides data loaders and a pre-populated Postgres image (historical).
  Repo: https://github.com/mcekovic/tennis-crystal-ball (295★, Apache-2.0 code; algorithms/content CC BY-NC-SA 4.0 per README)
  Use for: schema reference, Elo/tournament/player model ideas, Postgres backend reference.
  Caution: do not copy CC BY-NC-SA algorithm/data content into Betdash; code license is Apache-2.0 but check file-level notices.

### Medium fit (non-tennis / format references)
- **openfootball/football.json** (CC0) — clean JSON sports data format reference. https://github.com/openfootball/football.json
- **footballcsv/england** (CC0) — CSV sports data format reference. https://github.com/footballcsv/england
- **football-data.co.uk** — football odds/results datasets (format/method reference for odds + outcomes). https://www.football-data.co.uk/

## 2) Repositories / example projects

### High fit
- **mcekovic/tennis-crystal-ball** (Java/Spring/Postgres, Apache-2.0 code) — full tennis stats + Elo + match prediction/tournament forecast product.
  https://github.com/mcekovic/tennis-crystal-ball
  Useful for Betdash: Elo variants (surface/set/game/tie-break), prediction explanation UX, Postgres-backed stats architecture, data-loader design.

- **hikmatazimzade/tennis-ai** (Python/ML, MIT, 69★) — tennis match winner prediction with multiple models + web UI.
  https://github.com/hikmatazimzade/tennis-ai
  Useful: feature/model baselines to benchmark against; keep Betdash walk-forward/no-leakage rules.

- **georgedouzas/sports-betting** (Python, MIT, 867★) — sports betting AI tools / backtesting framework.
  https://github.com/georgedouzas/sports-betting
  Useful: data-loader/bettor/backtest architecture patterns. Caution: includes betting strategy tooling; import only evaluation/math ideas, no auto-staking.

- **octosport/octopy** (Python, MIT, 76★) — soccer analytics methods (Poisson/Shin/ML).
  https://github.com/octosport/octopy
  Useful: Shin/no-vig references; adapt only math, not soccer market assumptions.

### Medium/low fit (reference)
- **AlphaPy** (Apache-2.0, 1794★) — AutoML for trading/sports betting. https://github.com/ScottfreeLLC/AlphaPy (heavy/general; use as feature-engineering reference only).
- **awesome-sports-betting** (MIT) — curated tools/datasets/books. https://github.com/ianalloway/awesome-sports-betting
- Existing project notes: `docs/research/analog-imports-2026-12.md`, `docs/research/tools-improving-betdash.md`.

## 3) AI models / methods (relevant to Betdash)

- **Elo / surface-specific Elo / margin-aware Elo** — baseline strength model; good for tennis pre-match. (See tennis-crystal-ball feature set; also common in tennis prediction repos.)
- **Logistic regression / gradient boosting (XGBoost/LightGBM/CatBoost)** — tabular baseline/classifier; must use walk-forward split and calibration.
- **Probability calibration** (Platt/isotonic/beta; reliability bins/Brier/logloss) — directly relevant; Betdash already tracks Brier/logloss/calibration.
- **De-vig / fair probability models**: proportional, power, Shin (Shin 1993) — useful for market benchmark probs; Shin now implemented in `src/betdash/markets/de_vig.py`.
- **CLV (closing line value) + CLV split** — evaluate price quality vs close; diagnostic only (no staking). Implemented: `compute_clv`, `clv_split`.
- **Bayesian/Bradley-Terry / Dixon-Coles style** — more relevant to football goals; for tennis consider point-game-set hierarchical models only as research refs.
- **Neural nets / LSTM** — only after strong tabular baselines + leakage controls; risk of overfit on small tennis datasets.

## 4) Articles / papers (starting set)

- Dixon, Coles (1997), *Modelling Association Football Scores and Inefficiencies in the Football Betting Market* — https://www.jstor.org/stable/2986290 (market inefficiency/modeling baseline; football-specific but useful methodology).
- Shin (1993), *Measuring the Incidence of Insider Trading in a Market for State-Contingent Claims* — basis for Shin de-vig (searchable via DOI/title; used as method reference in code/docs).
- Kovalchik, S. (2016), *Searching for the GOAT of tennis win prediction* (JQAS) — tennis prediction model comparison reference (use title/DOI lookup).
- Elo, A. (1978), *The Rating of Chessplayers, Past and Present* — Elo rating foundation.
- Niculescu-Mizil & Caruana (2005), *Predicting Good Probabilities With Supervised Learning* — calibration motivation.
- Brier (1950), *Verification of Forecasts Expressed in Terms of Probability* — Brier score.
- Gneiting & Raftery (2007), *Strictly Proper Scoring Rules, Prediction, and Estimation* — log loss/Brier/proper scoring.
- Wunderlich & Memmert (2018), *The Betting Odds Rating System: Using soccer forecasts to forecast soccer* — odds as benchmark / ELO+odds ideas.
- Walsh & O'Malley (2014) / tennis point models (Markov point-game-set) — theoretical basis for tennis simulation markets.

## 5) Backends / tools for improvement

### Already in project
- Python 3.12+ / SQLite (canonical append-only source of truth), Streamlit dashboard, local CLI/tray/worker, Ruff/Pyright/Pytest/Pre-commit/GitHub Actions.

### Good backend/tool candidates (safe)
- **PostgreSQL** — only if/when multi-process/query scale exceeds SQLite; tennis-crystal-ball is a reference architecture. Keep SQLite canonical unless migration is justified.
- **DuckDB** — local analytical queries over snapshots/backtest exports (no server, fits local-first).
- **Parquet/Arrow** — export snapshots/features for reproducible offline analysis.
- **FastAPI** (optional) — read-only local API for dashboards/tools; no betting execution endpoints.
- **MLflow or simple JSONL/SQLite experiment log** — track model runs/params/metrics (Betdash already has model runs/artifacts; extend carefully).
- **Great Expectations / pandera / pydantic** — data validation for ingested odds/results snapshots.
- **Hypothesis** — property-based tests for odds math invariants.
- **uv** — faster reproducible Python env/tooling.

### Not a fit / avoid
- Paid odds feeds/APIs as required dependency.
- Auto-betting executors, bankroll auto-staking, order placement.
- LLM agents that place bets or give financial advice.

## 6) Concrete next steps for Betdash

1. Build a small import adapter for **tennis-data.co.uk** CSV/XLSX into a separate analysis table (not canonical live source) for calibration/backtest experiments.
2. Evaluate **DuckDB + Parquet** export for heavy analytics without touching SQLite hot path.
3. Add **pandera/pydantic** validation schema for snapshot/result ingestion rows.
4. Add **Hypothesis** property tests for `de_vig`/`consensus`/`clv` invariants.
5. Benchmark model candidates (Elo/logreg/GBDT) on walk-forward splits with Brier/logloss/CLV/calibration; keep baseline comparison.
6. Use TML/tennis-crystal-ball only as schema/feature references after license review; do not copy restricted content.
