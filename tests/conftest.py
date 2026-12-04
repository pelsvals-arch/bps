"""Test session setup.

Import torch before lightgbm/xgboost in this ROCm environment. Some native
deps loaded by boosting libs can make a later torch import fail with missing
librocm_sysdeps_numa.so.1; preloading torch keeps the test order independent.
"""

from __future__ import annotations

try:
    import torch  # noqa: F401
except Exception:
    pass
