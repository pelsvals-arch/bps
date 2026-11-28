# Backtest Lab presentation design

## Intent

After the settled-prediction metrics change, Backtest Lab shows honest numbers but presents them as a raw Python dictionary. The low-sample warning is buried inside that dictionary, and the "no settled predictions" branch can never fire because `settled_prediction_report()` always returns a `BacktestReport` object. A user cannot tell at a glance whether results are usable, and a warning about weak evidence is easy to miss.

## Goals

- Show the settled-count, ROI, Brier, CLV and hit rate as readable metric cards.
- Surface `edge_warning` through `st.warning`.
- Use `settled_count == 0` for the empty state.
- Keep the existing prediction table, CLV chart and no-betting-execution caption.

## Non-goals

- No changes to metric computation, SQL, schema, adapters, `FEATURES_VERSION`, or dependencies.
- No betting recommendations and no implication that historical settled results are an out-of-sample backtest.
- No GitHub push or PR.

## Approaches

1. **Leave the raw dictionary** — rejected: the warning is invisible in practice and the empty state is dead code.
2. **Only reword the caption** — rejected: it does not fix the dead branch or the buried warning.
3. **Render an explicit honest state** — chosen: key metrics as `st.metric`, `edge_warning` as `st.warning`, empty state from `settled_count`, keep the table and caption. Cost: the renderer has a few more lines, but no data or interface changes.

## Design

`StreamlitRuntime._render_backtest_lab(st, px)` reads `data = self.backtest_lab()`:

- If `summary.get("settled_count", 0) == 0`, call `st.info("No settled predictions are available yet.")` and return.
- If `summary.get("edge_warning")` is truthy, call `st.warning(...)` with that text.
- Show `settled_count`, `roi`, `brier`, `clv` and `hit_rate` via `st.metric` when present; ROI and hit rate are formatted as percentages, Brier and CLV to three decimals.
- Keep `n_events`/`n_results`/`paper_only`, the prediction table and the CLV histogram.
- Keep the caption saying these are historical settled predictions, not an out-of-sample backtest, and that no betting execution occurs.

## Constraints

- Python `>=3.12,<3.13`; full pytest suite stays green.
- TDD: every behavior gets a failing test before implementation.
- Commit with contextual-commits action lines.
- Work only in `.worktrees/impl`; do not amend earlier commits or touch GitHub.
