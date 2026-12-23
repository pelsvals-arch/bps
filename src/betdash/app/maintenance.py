"""Run the heavy maintenance pass outside the hot worker."""

from __future__ import annotations

from typing import Any

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.logging_setup import configure_logging
from betdash.models.trainer import Trainer
from betdash.models.trial_log import append_trial_record


def run_maintenance(settings: Settings | None = None) -> dict[str, Any]:
    """Refit the model in the heavy contour and return the maintenance report."""
    configure_logging()
    settings = settings or Settings()
    repository = Repository(settings.db_path, init=False)
    trainer = Trainer(repository, settings, heavy_work=True)
    report = trainer.run_maintenance()
    if isinstance(report, dict):
        append_trial_record(settings.checkpoint_dir, report)
    return report
