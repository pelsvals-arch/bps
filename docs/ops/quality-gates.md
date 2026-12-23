# Quality gates

CI (`.github/workflows/ci.yml`) and local checks run on Python 3.14.

Required green checks:

```bash
.venv/bin/ruff check src tests scripts
.venv/bin/ruff format --check src tests scripts
.venv/bin/pyright
PYTHONPATH=src .venv/bin/python -m pytest -q
.venv/bin/pip-audit
```

Notes:
- `pytest` enforces coverage (`--cov=betdash --cov-fail-under=60`, see `pyproject.toml`).
- `pyright` uses `typeCheckingMode=basic` over `src/`.
- `pip-audit` may report vulnerabilities in the local toolchain environment (e.g. `setuptools`); fix by upgrading the affected tool/package in the environment and re-running.
- `uv run pip check` is clean for the project venv. Non-project tools that pin older transitive deps (`tabpfn-client`, `browser-use`, `browser-harness`) are kept in `~/.venvs/betdash-tools` (see `docs/ops/tools-venv.md`).

Model/backtest sanity review checklist: `docs/ops/backtest-sanity-checklist.md`.

SQLite audit/repair/recovery runbook: `docs/ops/db-maintenance.md` (commands `db-audit`, `repair-db`, `rebuild-db`, `compact-snapshots`, `prune-artifacts`).
