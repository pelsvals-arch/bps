"""Core application modules."""

from typing import TYPE_CHECKING, Any

__version__ = "1.0.0"

__all__ = [
    "__version__",
    "render_unit",
    "render_worker_unit",
    "install_service",
    "remove_service",
    "install_worker",
    "remove_worker",
    "run_dashboard",
    "StreamlitRuntime",
    "worker_lock_path",
    "acquire_worker_lock",
    "release_worker_lock",
    "Settings",
    "Repository",
    "link_prediction_results",
    "backfill_prediction_outcomes",
    "refresh_closing_lines",
    "backfill_clv",
    "EntityRegistry",
    "ingest_recent_results",
    "configure_logging",
    "Trainer",
    "Collector",
    "emit_alert",
    "TrayController",
]

_LAZY = {
    "render_unit": ("betdash.app.service", "render_unit"),
    "render_worker_unit": ("betdash.app.service", "render_worker_unit"),
    "install_service": ("betdash.app.service", "install_service"),
    "remove_service": ("betdash.app.service", "remove_service"),
    "install_worker": ("betdash.app.service", "install_worker"),
    "remove_worker": ("betdash.app.service", "remove_worker"),
    "run_dashboard": ("betdash.app.dashboard", "run_dashboard"),
    "StreamlitRuntime": ("betdash.app.dashboard", "StreamlitRuntime"),
    "worker_lock_path": ("betdash.app.worker", "worker_lock_path"),
    "acquire_worker_lock": ("betdash.app.worker", "acquire_worker_lock"),
    "release_worker_lock": ("betdash.app.worker", "release_worker_lock"),
    "Settings": ("betdash.config", "Settings"),
    "Repository": ("betdash.db.repository", "Repository"),
    "link_prediction_results": ("betdash.analytics.prediction_links", "link_prediction_results"),
    "backfill_prediction_outcomes": (
        "betdash.analytics.prediction_outcomes",
        "backfill_prediction_outcomes",
    ),
    "refresh_closing_lines": ("betdash.backtest.closing", "refresh_closing_lines"),
    "backfill_clv": ("betdash.backtest.clv", "backfill_clv"),
    "EntityRegistry": ("betdash.normalize", "EntityRegistry"),
    "ingest_recent_results": ("betdash.live.tennis_explorer", "ingest_recent_results"),
    "configure_logging": ("betdash.logging_setup", "configure_logging"),
    "Trainer": ("betdash.models.trainer", "Trainer"),
    "Collector": ("betdash.ingest.collector", "Collector"),
    "emit_alert": ("betdash.ingest.collector", "emit_alert"),
    "TrayController": ("betdash.app.tray", "TrayController"),
}


if TYPE_CHECKING:
    from betdash.analytics.prediction_links import link_prediction_results
    from betdash.analytics.prediction_outcomes import backfill_prediction_outcomes
    from betdash.app.dashboard import StreamlitRuntime, run_dashboard
    from betdash.app.service import (
        install_service,
        install_worker,
        remove_service,
        remove_worker,
        render_unit,
        render_worker_unit,
    )
    from betdash.app.tray import TrayController
    from betdash.app.worker import (
        acquire_worker_lock,
        release_worker_lock,
        worker_lock_path,
    )
    from betdash.backtest.closing import refresh_closing_lines
    from betdash.backtest.clv import backfill_clv
    from betdash.config import Settings
    from betdash.db.repository import Repository
    from betdash.ingest.collector import Collector, emit_alert
    from betdash.live.tennis_explorer import ingest_recent_results
    from betdash.logging_setup import configure_logging
    from betdash.models.trainer import Trainer
    from betdash.normalize import EntityRegistry


def __getattr__(name: str) -> Any:
    if name not in _LAZY:
        raise AttributeError(name)
    module_name, attr = _LAZY[name]
    module = __import__(module_name, fromlist=[attr])
    value = getattr(module, attr)
    globals()[name] = value
    return value
