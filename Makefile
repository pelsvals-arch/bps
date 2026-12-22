.PHONY: setup lint format format-check test typecheck audit doctor check run-tray run-dashboard install-service install-autostart pre-commit cache-prune

PYTHON ?= .venv/bin/python
PIP ?= .venv/bin/pip
VENV ?= .venv

setup:
	python3 -m venv $(VENV)
	$(PIP) install --upgrade pip
	$(PIP) install -e '.[dev]'
	$(PYTHON) -m pre_commit install || true

lint:
	$(VENV)/bin/ruff check src tests scripts

format:
	$(VENV)/bin/ruff format src tests scripts

format-check:
	$(VENV)/bin/ruff format --check src tests scripts

typecheck:
	$(VENV)/bin/pyright

audit:
	$(VENV)/bin/pip-audit

test:
	PYTHONPATH=src $(PYTHON) -m pytest -q

doctor:
	PYTHONPATH=src $(PYTHON) -m betdash.app doctor

check:
	PYTHONPATH=src $(PYTHON) -m betdash.app --check

run-tray:
	PYTHONPATH=src $(PYTHON) -m betdash.app --tray

run-dashboard:
	PYTHONPATH=src $(PYTHON) -m streamlit run src/betdash/app/dashboard_page.py

install-service:
	PYTHONPATH=src $(PYTHON) -m betdash.app install-service

install-autostart:
	PYTHONPATH=src $(PYTHON) -m betdash.app install-autostart

pre-commit:
	$(VENV)/bin/pre-commit run --all-files

# Local uv cache hygiene (no-op if uv is not installed).
cache-prune:
	@command -v uv >/dev/null 2>&1 && uv cache prune || echo "uv not on PATH; skip cache-prune"
