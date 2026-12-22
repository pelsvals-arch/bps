from betdash.config import Settings


def test_settings_defaults():
    settings = Settings()

    assert settings.poll_seconds == 120
    assert settings.snapshot_prune_interval_hours == 12
    assert set(settings.bookmaker_hosts) == {
        "pari",
        "fonbet",
        "bettery",
        "marathon",
        "winline",
    }
    assert settings.db_path
    assert settings.checkpoint_dir
    assert settings.max_daily_loss == float("inf")


def test_settings_tabpfn_defaults():
    settings = Settings(_env_file=None)

    assert settings.enable_tabpfn is False
    assert settings.tabpfn_model_path is None
    assert settings.tabpfn_model_version == "v3.5-fast"


def test_settings_tabpfn_can_be_overridden():
    settings = Settings(enable_tabpfn=True, tabpfn_model_path="/tmp/model.ckpt")

    assert settings.enable_tabpfn is True
    assert settings.tabpfn_model_path == "/tmp/model.ckpt"


def test_settings_can_be_overridden(monkeypatch, tmp_path):
    monkeypatch.setenv("POLL_SECONDS", "30")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "custom.sqlite"))

    settings = Settings()

    assert settings.poll_seconds == 30
    assert settings.db_path == str(tmp_path / "custom.sqlite")
