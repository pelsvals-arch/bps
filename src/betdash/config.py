"""Runtime configuration loaded from environment variables and ``.env``."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_BOOKMAKER_HOSTS: dict[str, str] = {
    "pari": "https://pari.ru",
    "fonbet": "https://fon.bet",
    "bettery": "https://bettery.ru",
    "marathon": "https://new.marathonbet.ru",
    "winline": "https://winline.ru",
}

# Bookmakers actually polled by the worker (see dashboard.default_adapters).
# pari/bettery share the json_family feed with fonbet and are intentionally
# not polled (commit a464a24); their old adapter_health rows must not be
# reported as stale by doctor.
ACTIVE_BOOKMAKERS: tuple[str, ...] = ("fonbet", "marathon", "winline", "polymarket")


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def default_env_file() -> Path:
    """Return the project-local .env path, independent of the current directory."""
    return PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    """Application settings.

    Every field can be overridden with an environment variable of the same
    name in upper case (for example ``POLL_SECONDS=30``).
    """

    model_config = SettingsConfigDict(
        env_file=default_env_file(),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    db_path: str = "data/betdash.sqlite"
    # 120s balances freshness vs load for 24/7 hot worker (was 300).
    poll_seconds: int = 120
    snapshot_keep_days: int = 60
    snapshot_prune_interval_hours: int = 12
    bookmaker_hosts: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_BOOKMAKER_HOSTS))
    checkpoint_dir: str = "data/checkpoints"
    enable_tabpfn: bool = False
    tabpfn_model_path: str | None = None
    tabpfn_model_version: str = "v3.5-fast"
    # "auto" uses CUDA when available. Set to "cpu" to avoid ROCm/CUDA hangs.
    tabpfn_device: str = "auto"
    model_backend: str = "auto"
    backend_tuning_enabled: bool = False
    backend_tuning_rows_limit: int = 1500
    backend_tuning_refresh_days: int = 7
    backend_tuning_min_days: int = 28
    simulation_comparison_simulations: int = 2000
    simulation_comparison_seed: int = 7
    max_daily_loss: float = float("inf")
    max_predictions: int = 1500
    prediction_keep_days: int = 21
    # Settled outcomes / score distributions power calibration and CLV reports,
    # so keep them far longer than transient prediction rows.
    prediction_artifact_keep_days: int = 90
    # Merge duplicate canonical events (same participants + start hour) during
    # daily maintenance. Disable to keep dedup a manual, reviewed step.
    dedup_auto_apply: bool = True
    # Tighter budget keeps hot path responsive under memory pressure.
    prediction_refresh_budget_seconds: float = 45.0
    tennis_prediction_horizon_hours: int = 72
    dashboard_workers_enabled: bool = True
    holdout_days: int = 60
    calibration_min_samples: int = 100
    kelly_fraction: float = 0.25
    min_edge: float = 0.03
    max_event_exposure: float = 100.0
    max_daily_exposure: float = 500.0
    alert_webhook_url: str | None = None
    alert_degraded_polls: int = 5
    flashscore_api_url: str = "http://127.0.0.1:8000"

    @model_validator(mode="after")
    def _resolve_paths(self) -> "Settings":
        root = PROJECT_ROOT
        for name in ("db_path", "checkpoint_dir"):
            value = Path(getattr(self, name)).expanduser()
            if not value.is_absolute():
                value = (root / value).resolve()
            else:
                value = value.resolve()
            object.__setattr__(self, name, str(value))
        return self
