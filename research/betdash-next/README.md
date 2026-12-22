# BetDash Next — isolated forecasting research

This independent candidate lives under `research/betdash-next/`. The repository-root application remains the control/baseline and is not changed by this experiment. Nothing in this package is imported by the production application or connected to its worker.

## Current candidate (EXP-001)

- Strict canonical match CSV contract and explicit odds timestamp validation.
- Prequential overall Elo and shrinkage-based surface Elo.
- All matches on a UTC calendar day receive the same pre-day rating state; outcomes update only after the whole date batch. Stateful incremental transforms reject repeated or out-of-order UTC days.
- Expanding chronological out-of-fold windows with a final chronological holdout.
- L2-regularised logistic regression; feature vectorisation and scaling fit inside each training fold. A Platt calibrator is fitted on a later chronological slice of the training period only; raw and calibrated probabilities are both retained.
- Log loss, Brier, AUC, accuracy, calibration intercept/slope, reliability bins/ECE, matched-market scores and paired UTC-date-cluster bootstrap intervals.
- Read-only exporter from an immutable BetDash SQLite snapshot to a date-precision canonical CSV. Player slots are sorted by canonical ID independently of the winner; the winner target and both class counts are reported separately.
- Export provenance retains raw source/result/canonical league labels and manifest counts by source so missing tour classification can be diagnosed rather than guessed. `tournament_id` is left blank unless a verified tournament key exists.

The logistic model is an experiment, not presumed to be better than Elo. No real-data performance claim is made until the owner's historical snapshot is exported and evaluated.

## Export and run

Python 3.13+:

```bash
cd research/betdash-next
python -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest -q
.venv/bin/python -m betdash_next --help

# First create a separate immutable DB snapshot, then export from that copy:
.venv/bin/betdash-next-export --db /path/to/betdash-snapshot.sqlite \
  --output /tmp/betdash-next-matches.csv
.venv/bin/betdash-next --input /tmp/betdash-next-matches.csv \
  --output /tmp/betdash-next-report.json \
  --predictions /tmp/betdash-next-predictions.csv
```

The exporter opens SQLite in read-only/query-only mode. It never writes to the source DB. It exports only result rows whose winner/loser names map unambiguously to the canonical participant IDs. Surface is marked unknown because the selected results schema does not guarantee it; best-of is inferred conservatively from league labels. Date-only matches are batched by UTC date and no odds are attached.

## Evidence status

- Unit/contract/temporal tests are synthetic correctness checks only. Isolated GitHub Actions passed on the current candidate before the documentation-only checkpoint.
- Synthetic data does not establish tennis forecasting skill.
- Real-data benchmark, matched-coverage market comparison and local replay remain pending an owner-provided database snapshot.
- Candidate and baseline must be evaluated on the exact same eligible matches, timestamps and information set before any integration decision.

No production database mutation, main-branch change, automatic merge or deployment is performed here.
