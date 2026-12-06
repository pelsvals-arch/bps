# BetDash

Local tennis pre-match betting research dashboard (v1.0.x line).

- Source of truth: append-only SQLite snapshots (`data/betdash.sqlite`)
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
make format   # or: .venv/bin/ruff format --check src tests scripts
make typecheck
make test
```

See `docs/RELEASE-1.0.md` for release scope/limitations and `docs/ops/` for operations.
