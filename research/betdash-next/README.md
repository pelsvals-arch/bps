# BetDash Next — isolated forecasting research

This is an independent candidate implementation under `research/betdash-next/`. The repository-root application remains the control/baseline and is not changed by this experiment. Nothing in this package is imported by the production application or connected to its worker.

## Current candidate (EXP-001)

- Strict canonical match CSV contract and explicit odds timestamp validation.
- Prequential overall Elo and shrinkage-based surface Elo.
- All matches on a UTC calendar day receive the same pre-day rating state; outcomes update only after the whole date batch has been feature-built.
- Expanding chronological out-of-fold windows with a final chronological holdout.
- L2-regularised logistic regression; feature vectorisation and scaling fit inside each training fold.
- Log loss, Brier, AUC, accuracy, calibration intercept/slope, reliability bins/ECE, matched-market scores and paired UTC-date-cluster bootstrap intervals.

The logistic model is an experiment, not presumed to be better than Elo. No real-data performance claim is made until the owner's historical snapshot is exported and evaluated.

## Export and run

Prepare a separate, immutable canonical CSV snapshot; do not point this tool at the live database. Required and optional columns are defined in [DATA_CONTRACT.md](DATA_CONTRACT.md). The root production database must never be written by this package.

Python 3.13+:

```bash
cd research/betdash-next
python -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest -q
.venv/bin/python -m betdash_next --help
.venv/bin/python -m betdash_next \
  --input /path/to/immutable-matches.csv \
  --output /tmp/betdash-next-report.json \
  --predictions /tmp/betdash-next-predictions.csv
```

The report and predictions are written to local paths. The input file SHA-256, date range, fold boundaries and sample sizes are recorded.

## Evidence status

- Unit/contract/temporal tests are synthetic correctness checks only.
- Synthetic data does not establish tennis forecasting skill.
- A real historical benchmark, matched-coverage market comparison and local replay remain pending an owner-provided database snapshot.
- Candidate and baseline must be evaluated on the exact same eligible matches, timestamps and information set before any integration decision.

No production database mutation, main-branch change, automatic merge or deployment is performed here.
