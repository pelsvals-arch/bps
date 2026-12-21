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

## Cache invalidation (uv)

CI uses `astral-sh/setup-uv` with `enable-cache: true`.

| Trigger | What happens |
|---------|----------------|
| Change `uv.lock` or `pyproject.toml` | Automatic miss — new cache key from `cache-dependency-glob` |
| Bump `env.CACHE_VERSION` in the workflow (`v1` → `v2`) | Manual full invalidation for all jobs using that suffix |
| Change Python version in the matrix / suffix | Separate cache namespace (`cache-suffix` includes `py3.14`) |
| Unused for ~7 days | GitHub evicts the entry |

Jobs `test`, `audit`, and `slow` share the same suffix pattern so a warm cache from one job can serve the others on the same lockfile.

To force a clean install after a bad cache or poisoned wheel: bump `CACHE_VERSION` in `.github/workflows/ci.yml` (and `release.yml` if needed) and push.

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
