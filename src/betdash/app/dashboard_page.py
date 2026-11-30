"""Streamlit page entrypoint.

Run with: PYTHONPATH=src streamlit run src/betdash/app/dashboard_page.py
"""

from __future__ import annotations

import sys
from pathlib import Path

# Allow `streamlit run src/betdash/app/dashboard_page.py` without PYTHONPATH.
_SRC = Path(__file__).resolve().parents[2]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from betdash.app.dashboard import run_dashboard_cached  # noqa: E402

if __name__ == "__main__":
    run_dashboard_cached()
else:
    # Streamlit executes the file as a script; ensure render on import.
    run_dashboard_cached()
