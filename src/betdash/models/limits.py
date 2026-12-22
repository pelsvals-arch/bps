"""Hot-path resource limits for the incremental trainer.

Kept in a small module so ops/CI can tune bounds without editing the large
trainer module. Import these names from ``betdash.models.trainer``-side code
or re-export there for a single source of truth.
"""

from __future__ import annotations

# Checkpoint / warm-start feature rows retained per process.
MAX_PROCESSED_ROWS = 1200

# Max new settled rows applied in one trainer step; remainder waits for next poll.
MAX_NEW_ROWS_PER_STEP = 120

# In-process score-distribution cache entries.
MAX_SCORE_CACHE_ENTRIES = 64

# Pending prediction UIDs deferred when the refresh budget is exhausted.
MAX_PENDING_PREDICTION_UIDS = 600
