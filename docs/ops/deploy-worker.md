# Deploy betdash-worker (user systemd)

## Overview

The background worker is a **user** unit (`betdash-worker.service`), installed by:

```bash
PYTHONPATH=src .venv/bin/python -m betdash.app --install-worker
```

That writes `~/.config/systemd/user/betdash-worker.service`, reloads the daemon, enables and restarts the unit (and the maintenance timer).

## One-time host setup

```bash
git clone https://github.com/pelsvals-arch/bps.git ~/bps   # or your path
cd ~/bps
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
loginctl enable-linger "$USER"   # keep user systemd after logout
PYTHONPATH=src .venv/bin/python -m betdash.app --install-worker
systemctl --user status betdash-worker.service
```

Install an SSH deploy key on the host (`authorized_keys`) matching `DEPLOY_SSH_KEY`.

## GitHub Actions secrets

| Secret | Meaning |
|--------|--------|
| `DEPLOY_HOST` | Hostname or IP |
| `DEPLOY_USER` | SSH user |
| `DEPLOY_SSH_KEY` | Private key (prefer key without passphrase) |
| `DEPLOY_PATH` | Absolute path to the repo clone |

Workflow: `.github/workflows/deploy-worker.yml`  
Triggers: **workflow_dispatch** and tags `v*`.

## Manual deploy

```bash
cd "$DEPLOY_PATH"
git pull --ff-only origin main
.venv/bin/pip install -e ".[dev]"
PYTHONPATH=src .venv/bin/python -m betdash.app --install-worker
systemctl --user is-active betdash-worker.service
```

## Checks

```bash
systemctl --user status betdash-worker.service
journalctl --user -u betdash-worker.service -n 50 --no-pager
tail -n 50 data/logs/betdash-worker.log
PYTHONPATH=src .venv/bin/python -m betdash.app doctor
```

## Notes

- Prefer tag or manual deploy over every push to `main`.
- `git pull --ff-only` refuses non-fast-forward; fix local commits on the host first.
- Hot-path defaults live in `src/betdash/config.py` and `src/betdash/models/limits.py`.
