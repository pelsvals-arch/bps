# Model CLV honesty and edge-verdict rule

**Bottom line: no edge over the market has been proven.** Real settled CLV on this
project's own data is negative, and the current holdout has no market baseline
(`market_n=0`, `edge_verdict.market_baseline_available=false`). The trainer's
`edge_verdict` exists to *gate* edge claims, not to assert them.

## Real settled CLV (project data, HANDOFF.md §12)

| market     | predictions | settled | CLV n | CLV avg |
|------------|-------------|---------|-------|---------|
| match_winner | 8234       | 1536    | 960   | **−0.0145** |
| total_games  | 3098       | 880     | 618   | **−0.0065** |
| game_handicap| 144        | 20      | 18    | −0.0394 |

Averaged across settled markets the model loses to the closing/de-vigged market
implied probability after the bookmaker's margin. This is expected for a
baseline Elo/Glicko + logreg/lightgbm research model and is **not** a signal to
stake real money.

## edge_verdict rule (trainer.py `_build_metrics`)

An edge claim requires **all** of:

1. `market_baseline_available` — the holdout has de-vigged market probabilities
   (`market_log_loss` is not null).
2. `market_baseline_sane` — no suspicious market sanity / inversion.
3. `model_beats_market_log_loss` — `delta_log_loss > 0` (model log-loss strictly
   below market on the **same** holdout).
4. `model_beats_market_brier` — `delta_brier > 0`.
5. `bootstrap_excludes_zero_log_loss` — the bootstrap CI for `delta_log_loss`
   excludes zero.
6. `bootstrap_excludes_zero_brier` — the bootstrap CI for `delta_brier` excludes
   zero.
7. `market_n` sufficient (>= settled sample threshold) before claiming edge.

The rule text in metrics:

```
model_log_loss < market_log_loss on same holdout (delta_log_loss > 0 means model better);
require bootstrap CI excludes zero and sufficient market_n before claiming edge
```

## What the dashboard / API must not show

- No "value bet", "edge", or "signal" marketing language backed by CLV.
- `/signals` (app/api.py) reports `edge_pct = model_p − implied` against the
  bookmaker-implied probability, **not** a proven edge over the market. It is a
  screening helper, not a staking recommendation.
- Every prediction row carries `is_research_only = true` and the reasons end with
  "Исследовательский прогноз, не рекомендация ставки." (research forecast, not a
  betting recommendation).

## No money gate

There is no `max_daily_loss`-enforced staking path, no auto-staking, and no
connection to any betting account. `MAX_DAILY_LOSS` defaults to `inf` and the
project is explicitly pre-match research only (README scope).

## How to prove an edge (future work)

1. Accumulate fresh processed rows in the current odds-snapshot window
   (~2026-11-30..2026-12-14) so holdout rows carry `market_p1`.
2. Run heavy maintenance:
   `BETDASH_MODEL_BACKEND=auto PYTHONPATH=src .venv/bin/python -m betdash.app --maintenance`
3. Check `data/checkpoints/trainer_maintenance_report.json` for
   `edge_verdict`, `holdout.market_n`, `bootstrap_excludes_zero_*`.
4. Only when `market_baseline_available=true` AND all bootstrap gates pass can
   an edge-over-market claim be considered; even then it is simulation, not
   financial advice.
