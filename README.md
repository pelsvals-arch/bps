# BetDash

Local tennis pre-match betting research dashboard (v1.0.x line).

- Source of truth: append-only SQLite snapshots (`data/betdash.sqlite`)
- Python: 3.14 (`>=3.14,<3.15`)
- Interfaces: CLI (`python -m betdash.app`), tray, Streamlit dashboard
- Scope: pre-match tennis research only (no automated staking, no paid APIs, no financial advice)

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
PYTHONPATH=src .venv/bin/python -m betdash.app doctor
PYTHONPATH=src .venv/bin/python -m streamlit run src/betdash/app/dashboard_page.py
```

## Quality gates

```bash
make lint
make format-check
make typecheck
make test
make audit
make pre-commit
```

## Odds utilities

Local conversion/value helpers (no paid APIs):

```bash
.venv/bin/python -m betdash.app odds convert --american -200
.venv/bin/python -m betdash.app odds ev --odds 2.0 --probability 0.6 --stake 10
.venv/bin/python -m betdash.app odds parlay --odds 2.0 --odds 1.5
.venv/bin/python -m betdash.app odds arb --match <flashscore-id>
```

`odds arb` uses the local Flashscore sidecar; it reports best cross-book prices and informational arbitrage/middle windows only, never places bets.

## Optional integrations

- Read-only MCP server for local agents: `.venv/bin/python -m betdash.app mcp` (install with `pip install -e '.[mcp]'`).
- Read-only FastAPI REST API over the local SQLite DB: `PYTHONPATH=src .venv/bin/python -m betdash.app.api --port 8000` (install with `pip install -e '.[api]'`).
  - `GET /health` — liveness probe
  - `GET /status` — repository status (adapter freshness, snapshot counts)
  - `GET /adapters` — per-bookmaker adapter health
  - `GET /predictions` — recent predictions across runs
  - `GET /signals` — value signals (model edge vs implied odds, screening only)
  - `GET /runs` — recent model runs with OOF metrics, edge verdict, backend selection
  - `GET /metrics` — latest model run's full metrics dict (model transparency)
- Non-project tooling (`tabpfn-client`, `browser-use`, `browser-harness`) lives in `~/.venvs/betdash-tools`; see `docs/ops/tools-venv.md`.
- Snapshot retention runs in the worker: `SNAPSHOT_KEEP_DAYS` (default 60) and `SNAPSHOT_PRUNE_INTERVAL_HOURS` (default 12). Manual check: `.venv/bin/python -m betdash.app prune-snapshots --keep-days 60 --dry-run`.
- DB health/repair: `python -m betdash.app db-audit`, `repair-db`, `rebuild-db`, `prune-artifacts`; see `docs/ops/db-maintenance.md` for dry-run/apply and backup steps.
- Read-only Polymarket prediction-market adapter as a second market reference (loaded by default in `default_adapters()`; no account, no order placement, public CLOB API only).
- Model honesty: settled CLV is negative on project data and no edge over the market has been proven — see `docs/ops/model-clv-honesty.md` for the `edge_verdict` rule and what the dashboard/API must not claim.

See `docs/RELEASE-1.0.md` for release scope/limitations and `docs/ops/` for operations.
