# Kelly Sizing

Fractional-Kelly stake sizing lives in `betdash.analytics.kelly_stake`:

```python
from betdash.analytics.kelly_stake import (
    kelly_fraction,
    fair_odds_from_prob,
    edge_pct,
    stake_size,
)
```

## Example

```python
result = stake_size(
    bankroll=10_000,
    model_prob=0.58,  # model confidence
    offered_odds=1.85,  # bookmaker decimal odds
    kelly_frac=0.25,  # quarter-Kelly
    max_fraction=0.05,  # never more than 5% of bankroll
    min_stake=10.0,
)
print(result.fraction)  # e.g. 0.0436
print(result.amount)  # e.g. 436.00
print(result.edge_pct)  # implied edge vs market margin
print(result.fair_odds)  # inverse of model prob
```

If the computed stake is below `min_stake`, `amount` and `fraction` are
zero — no position taken.
