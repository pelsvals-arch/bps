# Bet Dashboard

Local, personal betting-research dashboard focused on **tennis only**. It
collects public **pre-match** lines from six bookmakers, stores every
observation as an immutable SQLite snapshot, and uses walk-forward validation
to compare model probabilities with the market. Nothing here places bets,
automates accounts or runs a public server.

## Data sources and licenses

The project reads only public, unauthenticated pages and APIs. Bookmaker
interfaces are undocumented and may change at any time; each adapter records
its own health instead of failing the dashboard.

| Source | Used for | Terms |
| --- | --- | --- |
| Pari (`pari.ru`) | Public pre-match line | Public site data; personal, non-commercial research only. |
| Fonbet (`fon.bet`) | Public pre-match line | Public site data; personal, non-commercial research only. |
| Bettery (`bettery.ru`) | Public pre-match line | Public site data; personal, non-commercial research only. |
| Marathon (`marathonbet.ru`) | Public SSR line | Public site data; personal, non-commercial research only. |
| BetBoom (`betboom.ru`) | Public `siteapi` line | Public site data; personal, non-commercial research only. |
| Winline (`winline.ru`) | Public WebSocket line | Public site data; personal, non-commercial research only. |
| [tennis-data.co.uk](http://www.tennis-data.co.uk/) | Historical tennis results and odds | **Non-commercial use with attribution**; do not redistribute. |
| [tennis-sackmann-archive](https://github.com/JeffSackmann/tennis_sackmann) | Historical tennis results | **Non-commercial use with attribution**; no redistribution. |

The two tennis archives are explicitly non-commercial and require
attribution. Their data must not be redistributed, and the derived database
stays on the local machine.

## Layout

```
src/betdash/
  config.py          runtime settings (pydantic-settings)
  db/schema.sql      SQLite schema, WAL mode
  db/repository.py   init_db and append-only Repository
tests/
```

## Development

Python 3.12+ is supported (`>=3.12,<3.15`); 3.12 and 3.14 are CI-tested.

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/pre-commit install
make test  # or: PYTHONPATH=src .venv/bin/python -m pytest -q
```

Useful commands: `make lint`, `make format`, `make typecheck`, `make audit`, `make doctor`, `make check`, `make run-tray`.

Quality gates: CI runs ruff check/format, pyright, pytest+coverage, and pip-audit. See `CHANGELOG.md` and `docs/smoke/kde-tray-smoke.md`.

## Running the dashboard

Smoke check (no long-running services, **non-mutating**: does not create DB/schema if missing):

```bash
PYTHONPATH=src .venv/bin/python -m betdash.app --check
# or
PYTHONPATH=src .venv/bin/python -m betdash.cli --check
```

Deeper local diagnostics (also non-mutating): reports DB/autostart/service status and key import smoke checks.

```bash
PYTHONPATH=src .venv/bin/python -m betdash.app doctor
```

Run tray controller (recommended): starts dashboard subprocess and shows tray icon/state.

```bash
PYTHONPATH=src .venv/bin/python -m betdash.app --tray
```

Install user autostart (creates `~/.config/autostart/betdash-tray.desktop`) so BetDash tray starts on login:

```bash
PYTHONPATH=src .venv/bin/python -m betdash.app install-autostart
PYTHONPATH=src .venv/bin/python -m betdash.app autostart-status
PYTHONPATH=src .venv/bin/python -m betdash.app remove-autostart
```

Install the local dashboard service and the separate background worker (`collector + trainer + outcome backfill`). The dashboard no longer owns the periodic jobs; the worker does, and it runs without opening a browser:

```bash
PYTHONPATH=src .venv/bin/python -m betdash.app install-service
PYTHONPATH=src .venv/bin/python -m betdash.app install-worker
PYTHONPATH=src .venv/bin/python -m betdash.app service-status
systemctl --user status betdash-worker.service
PYTHONPATH=src .venv/bin/python -m betdash.app remove-worker
PYTHONPATH=src .venv/bin/python -m betdash.app remove-service
```

Notes: `install-service` creates `~/.config/systemd/user/betdash.service`; `install-worker` creates `~/.config/systemd/user/betdash-worker.service` and pins `DB_PATH` from the install-time environment. Logs go to `data/logs/`. For true 24/7 across reboots without login, enable lingering once: `sudo loginctl enable-linger $USER`. See `docs/ops/background-worker.md`.

Run dashboard directly (without tray):

```bash
PYTHONPATH=src .venv/bin/python -m streamlit run src/betdash/app/dashboard_page.py
```

CLI entrypoints are unified: `betdash.app.__main__` and `betdash.cli` delegate to the same canonical command implementation in `betdash.app.cli`.

Create a consistent SQLite backup:

```bash
PYTHONPATH=src .venv/bin/python -m betdash.app backup
# or to explicit path:
PYTHONPATH=src .venv/bin/python -m betdash.app backup /tmp/betdash-backup.sqlite
```

Prune old odds snapshots (destructive; use `--dry-run` first):

```bash
PYTHONPATH=src .venv/bin/python -m betdash.app prune-snapshots --keep-days 90 --dry-run
PYTHONPATH=src .venv/bin/python -m betdash.app prune-snapshots --keep-days 90
```

Log rotation example for 24/7 service logs: `docs/ops/logrotate-betdash.conf`.

Tray menu: Start/Stop dashboard, Open in browser, Show status, Quit tray (stops dashboard). Dashboard subprocess is controlled by tray; workers (collector + trainer) live inside dashboard process to avoid duplicates.

The SQLite database is the source of truth; `odds_snapshots` is append-only
and deduplicated on `(event_uid, bookmaker, market, outcome, observed_at,
adapter_version)`.
