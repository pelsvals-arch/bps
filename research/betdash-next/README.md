# BetDash Next — isolated forecasting research

This candidate is isolated under `research/betdash-next/`. The repository-root BetDash application remains the control/baseline. No candidate code is imported by the production worker.

## Current candidate

- Strict canonical match CSV contract and explicit odds timestamp validation.
- Prequential overall Elo and shrinkage-based surface Elo. Same-UTC-day matches share the same pre-day rating state.
- Expanding chronological out-of-fold windows and a final chronological holdout.
- L2 logistic regression with fold-local feature scaling and training-only chronological Platt calibration.
- Log loss, Brier, AUC, accuracy, calibration, reliability/ECE, matched-market scores and paired date-cluster bootstrap intervals.
- SQLite snapshot creation through the Online Backup API, integrity validation and SHA-256/schema provenance.
- Exporter-level enforcement: `export_sqlite()` itself refuses an input without a valid snapshot manifest, including direct Python API calls. The standard export command uses this guarded API.
- Export retains source/result/canonical league labels. Surface remains unknown where source schema does not guarantee it; tournament_id remains blank unless verified.

The model is an experiment, not presumed better than Elo or the market. No real-data performance claim is made until the owner's snapshot is exported and evaluated on temporal out-of-sample folds.

## Install

Python 3.13+:

```bash
cd research/betdash-next
python -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest -q
.venv/bin/python -m betdash_next --help
```

## Safe data workflow

**Never pass the production database directly to the exporter or model.** First create a new standalone snapshot. The source is opened read-only only by the snapshot operation; the destination must not already exist.

```bash
# Replace this with the actual local BetDash SQLite path.
SOURCE_DB="$HOME/betdash/data/betdash.sqlite"
SNAPSHOT="$HOME/betdash-research/betdash-snapshot.sqlite"

.venv/bin/betdash-next-snapshot \
  --source "$SOURCE_DB" \
  --output "$SNAPSHOT" \
  --min-free-bytes 67108864

# The exporter validates the adjacent *.sqlite.manifest.json itself.
.venv/bin/betdash-next-export \
  --db "$SNAPSHOT" \
  --output "$HOME/betdash-research/matches.csv"

# Run the model only on the canonical export, never on SQLite.
.venv/bin/betdash-next \
  --input "$HOME/betdash-research/matches.csv" \
  --output "$HOME/betdash-research/report.json" \
  --predictions "$HOME/betdash-research/predictions.csv"
```

Snapshot and export outputs should live outside the Git working tree. Do not upload or commit the database, raw CSV, predictions, model artifacts, secrets or other private data. The exporter refuses missing/tampered/mismatched manifests, checks SQLite integrity and schema fingerprint, and rechecks the snapshot hash immediately before reading. The output manifest carries the source snapshot fingerprint.

## Evidence status

- Synthetic unit tests verify contracts and temporal logic; they do not establish tennis forecasting skill.
- Latest observed GitHub Actions on candidate head `bc1092a950892868c504ea198658fc1440de7bdc`: both repository CI and isolated BetDash Next CI completed successfully on 2026-12-25.
- The research branch is 21 commits ahead and 1 commit behind main (comparison checked 2026-12-25). It is intentionally not force-synchronized; root main remains untouched.
- Real-data benchmark, market-matched comparison and local replay are pending a user-created snapshot.
- Candidate and baseline must be evaluated on identical eligible matches, timestamps and information sets before any integration decision.

No production database mutation, main-branch change, merge or deployment is performed here.
