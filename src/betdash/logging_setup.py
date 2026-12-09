"""Process-wide logging setup for the background contours.

The worker and the maintenance process run under systemd, which captures
stdout/stderr into ``data/logs``.  Python only emits ``WARNING`` and above by
default and neither contour configured a handler, so every ``logger.info``
(the per-phase timings, memory readings and backlog counters) was silently
discarded.  :func:`configure_logging` attaches one stdout handler so those
records reach the journal and the log files.
"""

from __future__ import annotations

import logging
import sys

_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S%z"


def configure_logging(level: int = logging.INFO) -> logging.Logger:
    """Attach a single stdout handler to the root logger and return it.

    Safe to call more than once: the handler is tagged and reused, so repeated
    calls do not duplicate output.
    """
    root = logging.getLogger()
    root.setLevel(level)
    if not any(getattr(handler, "_betdash_handler", False) for handler in root.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(level)
        handler.setFormatter(logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT))
        handler._betdash_handler = True  # type: ignore[attr-defined]
        root.addHandler(handler)
    return root
