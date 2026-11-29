# BetDash 1.0

The first frozen release of the local, tennis-only betting research dashboard.

## Scope

- Six public pre-match bookmaker adapters plus a live SofaScore scoreboard client.
- Append-only SQLite snapshots as the source of truth; predictions, results and
  score distributions are linked by participants and date.
- Walk-forward training with honest OOF calibration, Welo/player-history
  features, empirical and Markov score distributions, and an explicit
  `FEATURES_VERSION` gate for retraining.
- Streamlit dashboard with market depth, accuracy, forecast-quality and Backtest
  Lab screens; local tray controller for start/stop.
- Non-goals: pre-match tennis research only — no automated staking, no paid
  APIs, no commercial redistribution. Output is not financial advice.

## Running

Python 3.12+ is supported (`>=3.12,<3.15`); 3.12 and 3.14 are CI-tested.

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
PYTHONPATH=src .venv/bin/python -m betdash.app --check
PYTHONPATH=src .venv/bin/python -m streamlit run src/betdash/app/dashboard_page.py
PYTHONPATH=src .venv/bin/python -m pytest -q
```

## Signals

`betdash signals` and `python -m betdash.app signals` share one implementation.
`edge_pct` is `(model_prob - 1 / odds) * 100`; candidates are deduplicated by
(event, market, line, outcome) and keep the newest `observed_at` snapshot.

## Known limitations

- Metrics are honest but narrow: OOF Brier/calibration are measured; ROI and
  Brier are also reported from settled predictions when available, and CLV uses
  closing lines. These are descriptive historical results, not out-of-sample
  evidence or betting advice. Flat-stake ROI is skipped when decimal odds are
  missing. Line-market predictions blend the
  fitted empirical/Markov score distribution with de-vigged bookmaker odds via
  the calibrated `alpha`; with no usable distribution they use market odds,
  with incomplete odds they use the score distribution alone. Line markets
  with no resolvable line are skipped; when no score distribution is available
  handicap predictions fall back to pure de-vigged market odds without the
  removed 0.15 edge heuristic. `match_winner` keeps using the calibrated
  model probability. `set_game_handicap` snapshots are priced from set 1 when
  no set index is supplied.
- `FEATURES_VERSION` is `baseline-v2`. A checkpoint with any other version is
  discarded on load (ratings and history reset, retraining from local results).
  Checkpoints live in the untracked `data/checkpoints/` directory.
- Dependencies have lower bounds only and there is no lock file; numpy, pandas
  and scikit-learn versions can move research metrics. Markov sampling uses a
  fixed seed (7); other estimators rely on library defaults.
- The archive branch has no common ancestor with `v1.0` — it is read-only
  archaeology, not a branch to merge.

## Data terms

Tennis archives from tennis-data.co.uk and the Jeff Sackmann archive are
non-commercial with attribution; derived data stays local and is not
redistributed. Bookmaker endpoints are undocumented research inputs and may
change without notice — adapter health is recorded per source.

## History

The 124 commits that led to this state are archived on the local branch
`pre-1.0` and as `pre-1.0.bundle` in the repository root.
The annotated tag `v1.0` still points to `4791dc2`, the frozen root commit
containing the complete release tree.
Local work after the release lives on `master` and `impl` and has not been
pushed. It added score-engine wiring,
settled-prediction metrics and Backtest Lab presentation. No remote was
rewritten. Restore the archive with:

```bash
git clone pre-1.0.bundle betdash-history
```

The bundle is ignored by git; keep a second copy on separate storage if the
history matters long-term.
