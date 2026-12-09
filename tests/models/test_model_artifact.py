import logging
import os
import pickle

import sklearn

from betdash.models.model_artifact import (
    ModelArtifact,
    artifact_path,
    load_model_artifact,
    rows_digest,
    save_model_artifact,
)

ROWS = [
    {"event_uid": "e1", "observed_at": "2026-01-01T00:00:00", "actual": 1},
    {"event_uid": "e2", "observed_at": "2026-01-02T00:00:00", "actual": 0},
]


def _artifact(**overrides):
    payload = dict(
        features_version="v1",
        backend_type="logreg",
        blend_components=(),
        blend_weight=0.5,
        model={"type": "logreg", "model": None, "features": []},
        rows_digest=rows_digest(ROWS),
        rows_count=len(ROWS),
        sklearn_version=sklearn.__version__,
        created_at="2026-12-08T00:00:00+00:00",
        source="hot",
    )
    payload.update(overrides)
    return ModelArtifact(**payload)


def test_save_and_load_roundtrip(tmp_path):
    assert save_model_artifact(tmp_path, _artifact()) == artifact_path(tmp_path)
    loaded = load_model_artifact(
        tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1"
    )
    assert loaded is not None
    assert loaded.backend_type == "logreg"
    assert loaded.rows_digest == rows_digest(ROWS)


def test_load_rejects_other_features_version(tmp_path):
    save_model_artifact(tmp_path, _artifact())
    assert (
        load_model_artifact(tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v2")
        is None
    )


def test_load_rejects_other_rows_digest(tmp_path):
    save_model_artifact(tmp_path, _artifact())
    assert (
        load_model_artifact(tmp_path, rows_digest_value="deadbeef", features_version="v1") is None
    )


def test_load_rejects_other_sklearn_version(tmp_path):
    save_model_artifact(tmp_path, _artifact(sklearn_version="0.0.1"))
    assert (
        load_model_artifact(tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1")
        is None
    )


def test_load_rejects_corrupt_file(tmp_path):
    artifact_path(tmp_path).write_bytes(b"not a pickle")
    assert (
        load_model_artifact(tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1")
        is None
    )


def test_rows_digest_ignores_order():
    assert rows_digest(ROWS) == rows_digest(list(reversed(ROWS)))


def test_load_rejects_foreign_payload(tmp_path):
    artifact_path(tmp_path).write_bytes(pickle.dumps({"not": "an artifact"}))
    assert (
        load_model_artifact(tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1")
        is None
    )


def test_load_rejects_unknown_format(tmp_path):
    save_model_artifact(tmp_path, _artifact(format=999))
    assert (
        load_model_artifact(tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1")
        is None
    )


def test_missing_artifact_is_not_a_warning(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        assert (
            load_model_artifact(tmp_path, rows_digest_value="deadbeef", features_version="v1")
            is None
        )
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_save_survives_concurrent_writer(tmp_path, monkeypatch):
    from betdash.models import model_artifact as module

    real_replace = os.replace
    calls = []

    def racing_replace(src, dst):
        calls.append(1)
        if len(calls) == 1:
            save_model_artifact(tmp_path, _artifact(backend_type="other"))
        return real_replace(src, dst)

    monkeypatch.setattr(module.os, "replace", racing_replace)
    save_model_artifact(tmp_path, _artifact(backend_type="outer"))
    loaded = load_model_artifact(
        tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1"
    )
    assert loaded is not None
    assert loaded.backend_type == "outer"


def test_load_waits_for_artifact_lock(tmp_path):
    import threading

    from betdash.models.model_artifact import _artifact_lock

    save_model_artifact(tmp_path, _artifact())
    loaded = []
    started = threading.Event()
    finished = threading.Event()

    def read_artifact() -> None:
        started.set()
        loaded.append(
            load_model_artifact(
                tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1"
            )
        )
        finished.set()

    with _artifact_lock(tmp_path):
        thread = threading.Thread(target=read_artifact)
        thread.start()
        assert started.wait(1.0)
        assert not finished.wait(0.05)

    assert finished.wait(1.0)
    thread.join(1.0)
    assert loaded[0] is not None


def test_load_rechecks_artifact_after_waiting_for_lock(tmp_path):
    import threading

    from betdash.models.model_artifact import _artifact_lock

    path = artifact_path(tmp_path)
    save_model_artifact(tmp_path, _artifact())
    loaded = []
    started = threading.Event()
    finished = threading.Event()

    def read_artifact() -> None:
        started.set()
        loaded.append(
            load_model_artifact(
                tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1"
            )
        )
        finished.set()

    with _artifact_lock(tmp_path):
        thread = threading.Thread(target=read_artifact)
        thread.start()
        assert started.wait(1.0)
        assert not finished.wait(0.05)
        path.unlink()

    assert finished.wait(1.0)
    thread.join(1.0)
    assert loaded[0] is None
