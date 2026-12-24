"""Test session setup.

Import torch before lightgbm/xgboost in this ROCm environment. Some native
deps loaded by boosting libs can make a later torch import fail with missing
librocm_sysdeps_numa.so.1; preloading torch keeps the test order independent.
"""

from __future__ import annotations

import importlib.util

if importlib.util.find_spec("torch") is not None:
    import torch  # noqa: F401

import pytest
from pydantic_settings import SettingsConfigDict

from betdash.config import Settings


@pytest.fixture(autouse=True)
def _isolate_artifact_hmac_key(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never touch the developer's real artifact signing key from tests."""
    monkeypatch.delenv("BETDASH_ARTIFACT_HMAC_KEY", raising=False)
    monkeypatch.setenv(
        "BETDASH_ARTIFACT_KEY_FILE", str(tmp_path / "artifact-keys" / "artifact-hmac.key")
    )


@pytest.fixture(autouse=True)
def _isolate_settings_from_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests independent from the project's .env file."""
    monkeypatch.setattr(
        Settings,
        "model_config",
        SettingsConfigDict(
            env_file=None,
            env_file_encoding="utf-8",
            env_ignore_empty=True,
            extra="ignore",
        ),
    )
