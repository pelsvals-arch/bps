# Quality gates

CI (`.github/workflows/ci.yml`) and local checks run on **Python 3.14**.

## When CI runs

Workflows trigger on `push` to `main` and on `pull_request` when these paths change:

- `src/**`, `tests/**`, `scripts/**`
- `pyproject.toml`, `uv.lock`
- `.github/workflows/**`, `.pre-commit-config.yaml`

Doc-only changes skip CI.

## Jobs

| Job | Required for merge | What it does |
|-----|-------------------|--------------|
| `test` | Yes (branch protection) | ruff check/format, pyright, pytest (not slow) + coverage ≥ 60%, uploads `coverage.xml` |
| `audit` | Recommended | `pip-audit` in a separate job so toolchain noise does not mix with unit failures |
| `slow` | No (`continue-on-error`) | `@pytest.mark.slow` tests; exit code 5 (none collected) is success |

Release tags (`v*`): `.github/workflows/release.yml` builds wheel/sdist and uploads `dist/` artifacts (no deploy yet).

## Local commands (match CI)

```bash
make setup          # venv + .[dev] + pre-commit hooks
make lint           # ruff check src tests scripts
make format-check   # ruff format --check
make typecheck      # pyright
make test           # pytest + coverage floor
make audit          # pip-audit
make pre-commit     # all hooks on the tree
```

Or the same gates without Make:

```bash
.venv/bin/ruff check src tests scripts
.venv/bin/ruff format --check src tests scripts
.venv/bin/pyright
PYTHONPATH=src .venv/bin/python -m pytest -q -m "not slow"
.venv/bin/pip-audit
```

## Notes

- Pytest enforces coverage (`--cov=betdash --cov-fail-under=60` in `pyproject.toml`; CI also writes `coverage.xml`).
- Pyright uses `typeCheckingMode=basic` over `src/`.
- `pip-audit` may flag the local toolchain (e.g. `setuptools`); upgrade the affected package and re-run.
- CI install uses **uv** (`uv pip install --system -e ".[dev]"`) for faster cold starts; local Make still uses pip/venv.

Model/backtest sanity checklist: `docs/ops/backtest-sanity-checklist.md`.
