import logging

import pytest

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.model_artifact import (
    ModelArtifact,
    artifact_path,
    rows_digest,
    save_model_artifact,
)
from betdash.models.trainer import Trainer

ROWS = [{"event_uid": "e1", "observed_at": "2026-01-01T00:00:00", "actual": 1}]


@pytest.fixture(autouse=True)
def _isolated_hmac_key(tmp_path, monkeypatch):
    monkeypatch.delenv("BETDASH_ARTIFACT_HMAC_KEY", raising=False)
    monkeypatch.setenv(
        "BETDASH_ARTIFACT_KEY_FILE", str(tmp_path / "isolated-keys" / "artifact-hmac.key")
    )


def _trainer(tmp_path, **kwargs) -> Trainer:
    return Trainer(
        Repository(str(tmp_path / "b.sqlite")),
        Settings(checkpoint_dir=str(tmp_path / "ckpt")),
        **kwargs,
    )


def test_artifact_wins_over_checkpoint_state(tmp_path):
    t1 = _trainer(tmp_path)
    t1._state["processed_rows"] = ROWS
    t1._state["model_backend"] = "logreg"
    t1._atomic_write_checkpoint()
    save_model_artifact(
        tmp_path / "ckpt",
        ModelArtifact(
            features_version=t1._state["features_version"],
            backend_type="catboost",
            blend_components=("a", "b"),
            blend_weight=0.7,
            model={"type": "stub", "model": None, "features": []},
            rows_digest=rows_digest(ROWS),
            rows_count=1,
            sklearn_version=__import__("sklearn").__version__,
            created_at="2026-12-08T00:00:00+00:00",
            source="maintenance",
        ),
    )
    t2 = _trainer(tmp_path)
    assert t2._model == {"type": "stub", "model": None, "features": []}
    assert t2._state["model_backend"] == "catboost"


def test_artifact_with_other_rows_is_ignored(tmp_path):
    t1 = _trainer(tmp_path)
    t1._state["processed_rows"] = ROWS
    t1._atomic_write_checkpoint()
    save_model_artifact(
        tmp_path / "ckpt",
        ModelArtifact(
            features_version=t1._state["features_version"],
            backend_type="catboost",
            blend_components=(),
            blend_weight=0.5,
            model={"type": "stub", "model": None, "features": []},
            rows_digest="deadbeef",
            rows_count=1,
            sklearn_version=__import__("sklearn").__version__,
            created_at="2026-12-08T00:00:00+00:00",
            source="maintenance",
        ),
    )
    assert _trainer(tmp_path)._model is None


def test_reload_picks_up_new_artifact_mtime(tmp_path):
    t = _trainer(tmp_path)
    assert t._reload_model_artifact_if_changed() is False
    save_model_artifact(
        tmp_path / "ckpt",
        ModelArtifact(
            features_version=t._state["features_version"],
            backend_type="catboost",
            blend_components=(),
            blend_weight=0.5,
            model={"type": "stub", "model": None, "features": []},
            rows_digest=t._rows_digest(),
            rows_count=0,
            sklearn_version=__import__("sklearn").__version__,
            created_at="2026-12-08T00:00:00+00:00",
            source="maintenance",
        ),
    )
    assert t._reload_model_artifact_if_changed() is True
    assert t._state["model_backend"] == "catboost"
    assert artifact_path(tmp_path / "ckpt").exists()


def test_save_does_not_overwrite_artifact_changed_since_load(tmp_path):
    import os
    from dataclasses import replace

    t = _trainer(tmp_path)
    checkpoint_dir = tmp_path / "ckpt"
    original = ModelArtifact(
        features_version=t._state["features_version"],
        backend_type="logreg",
        blend_components=(),
        blend_weight=0.5,
        model={"type": "stub", "model": None, "features": []},
        rows_digest=t._rows_digest(),
        rows_count=0,
        sklearn_version=__import__("sklearn").__version__,
        created_at="2026-12-08T00:00:00+00:00",
        source="hot",
    )
    path = save_model_artifact(checkpoint_dir, original)
    t._model = {"type": "stub", "model": None, "features": []}
    t._artifact_mtime_ns = path.stat().st_mtime_ns
    t._artifact_signature = ("stale",)

    replacement = replace(original, backend_type="catboost", source="maintenance")
    save_model_artifact(checkpoint_dir, replacement)
    replacement_mtime = path.stat().st_mtime_ns
    os.utime(path, ns=(path.stat().st_atime_ns, replacement_mtime + 1_000_000))

    t._save_model_artifact("hot")

    from betdash.models.model_artifact import load_model_artifact

    saved = load_model_artifact(
        checkpoint_dir,
        rows_digest_value=t._rows_digest(),
        features_version=t._state["features_version"],
    )
    assert saved is not None
    assert saved.backend_type == "catboost"


def test_save_artifact_failure_is_contained(tmp_path, monkeypatch, caplog):
    t = _trainer(tmp_path)
    t._model = {"type": "stub", "model": None, "features": []}
    monkeypatch.setattr(
        "betdash.models.trainer.save_model_artifact",
        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")),
    )
    with caplog.at_level(logging.ERROR):
        assert t._save_model_artifact("hot") is None
    assert any("artifact" in record.message for record in caplog.records)


def test_save_artifact_without_model_returns_none(tmp_path):
    t = _trainer(tmp_path)
    assert t._model is None
    assert t._save_model_artifact("hot") is None


def test_first_run_step_saves_artifact(tmp_path, monkeypatch):
    t = _trainer(tmp_path)
    monkeypatch.setattr(
        t,
        "_fit_model",
        lambda rows, **kwargs: {"type": "stub", "model": None, "features": []},
    )
    t.step()
    assert artifact_path(tmp_path / "ckpt").exists()
