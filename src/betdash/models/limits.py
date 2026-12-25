"""Hot-path resource limits for the incremental trainer.

trainer.py re-exports these names so tests can monkeypatch
``betdash.models.trainer.MAX_*``.
"""

from __future__ import annotations

# Newest feature rows kept in the checkpoint for warm-start metrics.
# Processed event uids are stored separately and are not trimmed here.
MAX_PROCESSED_ROWS = 1200

# New settled rows applied in one trainer step. The remainder waits for the
# next poll; processed uids are persisted, so work is not repeated.
MAX_NEW_ROWS_PER_STEP = 120

# In-process score-distribution cache. The oldest entry is dropped on overflow.
MAX_SCORE_CACHE_ENTRIES = 64

# Pending prediction UIDs kept when the refresh budget is exhausted.
MAX_PENDING_PREDICTION_UIDS = 600
