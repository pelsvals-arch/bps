.PHONY: setup lint format format-check test typecheck audit doctor check db-audit db-backup repair-db-dry run-tray run-dashboard install-service install-autostart pre-commit

PYTHON ?= .venv/bin/python
PIP ?= .venv/bin/pip
VENV ?= .venv
PIP_AUDIT ?= $(shell test -x $(VENV)/bin/pip-audit && echo $(VENV)/bin/pip-audit || echo pip-audit)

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
	# --skip-editable: local editable project; --timeout: avoid flaky PyPI read timeouts.
	# Ignored (still no fix version on PyPI as of 2026-12-24; local-only BetDash):
	#   CVE-2026-92786 (lightgbm<no-fix): OOB write via crafted malicious text model during SHAP prediction.
	#     LightGBM is quarantined in code (no extra, no auto/tuning use, smoke-gated) and
	#     remains only as a transitive tabpfn dependency; betdash never loads lightgbm models.
	#   CVE-2026-137940 (pillow<no-fix): ImageMath INT32_MIN div/mod overflow on crafted mode-I TIFF.
	#     Pillow is used only for in-memory tray icons; no external image/TIFF ingestion.
	$(PIP_AUDIT) --timeout 60 --progress-spinner off --skip-editable \
		--ignore-vuln CVE-2026-92786 \
		--ignore-vuln CVE-2026-137940

test:
	PYTHONPATH=src $(PYTHON) -m pytest -q

doctor:
	PYTHONPATH=src $(PYTHON) -m betdash.app doctor

check:
	PYTHONPATH=src $(PYTHON) -m betdash.app --check

db-audit:
	PYTHONPATH=src $(PYTHON) -m betdash.app db-audit --source data/betdash.sqlite

db-backup:
	PYTHONPATH=src $(PYTHON) -m betdash.app backup --keep 7

repair-db-dry:
	PYTHONPATH=src $(PYTHON) -m betdash.app repair-db --source data/betdash.sqlite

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
