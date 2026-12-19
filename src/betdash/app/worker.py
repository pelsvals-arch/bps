"""Long-running worker for collection, training, and outcome backfill."""

from __future__ import annotations

import json
import logging
import math
import os
import signal
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from apscheduler.schedulers import SchedulerNotRunningError
from apscheduler.schedulers.background import BackgroundScheduler

from betdash.analytics.prediction_links import link_prediction_results
from betdash.analytics.prediction_outcomes import backfill_prediction_outcomes
from betdash.app.dashboard import default_adapters
from betdash.backtest.closing import refresh_closing_lines
from betdash.backtest.clv import backfill_clv
from betdash.config import Settings
from betdash.db.maintenance import compact_snapshots, prune_old_snapshots
from betdash.db.repository import Repository
from betdash.ingest.collector import Collector, emit_alert
from betdash.live.tennis_explorer import ingest_recent_results
from betdash.logging_setup import configure_logging
from betdash.models.trainer import Trainer
from betdash.normalize import EntityRegistry

logger = logging.getLogger(__name__)

_RSS_LOG_INTERVAL_SECONDS = 300.0
_HOURLY_JOB_SECONDS = 3600
_CALIBRATION_DRIFT_THRESHOLD = 0.05
_CALIBRATION_DRIFT_WINDOW_DAYS = 30
_STORED_ECE_KEYS = ("ece", "holdout_ece", "oof_ece", "calibration_ece")
_rss_log_lock = threading.Lock()
_last_rss_log_at: float | None = None
