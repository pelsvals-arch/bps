import logging
import os
import pickle

import pytest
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


@pytest.fixture(autouse=True)
def _isolated_hmac_key(tmp_path, monkeypatch):
    """Keep the signing key in a per-test file outside any artifact dir."""
    monkeypatch.delenv("BETDASH_ARTIFACT_HMAC_KEY", raising=False)
    monkeypatch.setenv(
        "BETDASH_ARTIFACT_KEY_FILE", str(tmp_path / "isolated-keys" / "artifact-hmac.key")
    )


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
            save_model_artifact(tmp_path, _artifact(backend_type="hist_gb"))
        return real_replace(src, dst)

    monkeypatch.setattr(module.os, "replace", racing_replace)
    save_model_artifact(tmp_path, _artifact(backend_type="catboost"))
    loaded = load_model_artifact(
        tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1"
    )
    assert loaded is not None
    assert loaded.backend_type == "catboost"


def test_save_writes_hmac_and_backend_versions(tmp_path):
    from betdash.models.model_artifact import ARTIFACT_FORMAT, ARTIFACT_SCHEMA_VERSION

    assert save_model_artifact(tmp_path, _artifact()) == artifact_path(tmp_path)
    meta = __import__("json").loads((tmp_path / "trainer_model.json").read_text())
    assert meta["format"] == ARTIFACT_FORMAT == 3
    assert meta["schema_version"] == ARTIFACT_SCHEMA_VERSION
    assert meta["signature_hmac"]
    assert meta["backend_versions"]["sklearn"] == sklearn.__version__
    loaded = load_model_artifact(
        tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1"
    )
    assert loaded is not None
    assert loaded.backend_versions["sklearn"] == sklearn.__version__


def test_load_rejects_tampered_payload_with_valid_digest(tmp_path):
    import json

    save_model_artifact(tmp_path, _artifact())
    meta = json.loads((tmp_path / "trainer_model.json").read_text())
    tampered = pickle.dumps(_artifact(backend_type="catboost"), protocol=5)
    artifact_path(tmp_path).write_bytes(tampered)
    meta["payload_sha256"] = __import__("hashlib").sha256(tampered).hexdigest()
    (tmp_path / "trainer_model.json").write_text(json.dumps(meta))

    assert (
        load_model_artifact(tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1")
        is None
    )


def test_load_rejects_signed_artifact_without_key(tmp_path, monkeypatch):
    import shutil

    from betdash.models import model_artifact as module

    signed_dir = tmp_path / "signed"
    copied_dir = tmp_path / "copied"
    save_model_artifact(signed_dir, _artifact())
    copied_dir.mkdir()
    for name in ("trainer_model.pkl", "trainer_model.json"):
        shutil.copy2(signed_dir / name, copied_dir / name)
    monkeypatch.delenv("BETDASH_ARTIFACT_HMAC_KEY", raising=False)
    # Point the key-file env at a nonexistent file: no key anywhere.
    monkeypatch.setenv(
        "BETDASH_ARTIFACT_KEY_FILE", str(tmp_path / "no-such-dir" / "artifact-hmac.key")
    )

    assert (
        load_model_artifact(copied_dir, rows_digest_value=rows_digest(ROWS), features_version="v1")
        is None
    )
    assert module._artifact_hmac_key(copied_dir, create=False) is None


def test_load_accepts_env_hmac_key(tmp_path, monkeypatch):
    import shutil

    signed_dir = tmp_path / "signed"
    copied_dir = tmp_path / "copied"
    save_model_artifact(signed_dir, _artifact())
    copied_dir.mkdir()
    for name in ("trainer_model.pkl", "trainer_model.json"):
        shutil.copy2(signed_dir / name, copied_dir / name)
    key = (tmp_path / "isolated-keys" / "artifact-hmac.key").read_bytes()
    monkeypatch.setenv("BETDASH_ARTIFACT_HMAC_KEY", key.decode("ascii"))
    monkeypatch.setenv(
        "BETDASH_ARTIFACT_KEY_FILE", str(tmp_path / "no-such-dir" / "artifact-hmac.key")
    )

    assert (
        load_model_artifact(copied_dir, rows_digest_value=rows_digest(ROWS), features_version="v1")
        is not None
    )


def test_default_key_lives_outside_checkpoint_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("BETDASH_ARTIFACT_KEY_FILE", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    signed_dir = tmp_path / "signed"

    save_model_artifact(signed_dir, _artifact())

    assert (tmp_path / "xdg" / "betdash" / "artifact-hmac.key").exists()
    assert not (signed_dir / ".artifact_hmac.key").exists()
    assert (
        load_model_artifact(signed_dir, rows_digest_value=rows_digest(ROWS), features_version="v1")
        is not None
    )


def test_legacy_checkpoint_key_remains_readable(tmp_path, monkeypatch):
    monkeypatch.delenv("BETDASH_ARTIFACT_KEY_FILE", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "empty-xdg"))
    signed_dir = tmp_path / "signed"
    signed_dir.mkdir()
    (signed_dir / ".artifact_hmac.key").write_bytes(b"legacy-key-material")

    save_model_artifact(signed_dir, _artifact())

    assert (
        load_model_artifact(signed_dir, rows_digest_value=rows_digest(ROWS), features_version="v1")
        is not None
    )


def test_native_sklearn_and_blend_roundtrip(tmp_path):
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import StandardScaler

    X = [[0.0], [1.0], [2.0], [3.0]]
    y = [0, 0, 1, 1]
    logreg = Pipeline([("s", StandardScaler()), ("lr", LogisticRegression(max_iter=100))]).fit(X, y)
    hist = HistGradientBoostingClassifier(max_iter=5).fit(X, y)
    model = {
        "type": "blend_top2",
        "models": [
            {"type": "logreg", "model": logreg, "features": ["f"]},
            {"type": "hist_gb", "model": hist, "features": ["f"]},
            {"type": "constant", "p": 0.25},
        ],
    }
    save_model_artifact(
        tmp_path,
        _artifact(
            backend_type="blend_top2",
            blend_components=("logreg", "hist_gb"),
            model=model,
        ),
    )

    loaded = load_model_artifact(
        tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1"
    )

    assert loaded is not None
    assert loaded.format == 3
    assert loaded.model["type"] == "blend_top2"
    probs = [
        c["model"].predict_proba([[2.5]])[0] if "model" in c else c["p"]
        for c in loaded.model["models"]
    ]
    assert all(0.0 <= float(p[1]) <= 1.0 for p in probs[:2])
    assert loaded.model["models"][2] == {"type": "constant", "p": 0.25}


def test_native_catboost_roundtrip(tmp_path):
    catboost = pytest.importorskip("catboost")
    from betdash.models.estimators import fit_backend, predict_backend

    estimator = fit_backend("catboost", [[0.0], [1.0], [2.0], [3.0]], [0, 0, 1, 1])
    save_model_artifact(
        tmp_path,
        _artifact(
            backend_type="catboost",
            model={"type": "catboost", "model": estimator, "features": ["f"]},
        ),
    )

    loaded = load_model_artifact(
        tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1"
    )

    assert loaded is not None
    assert 0.0 <= predict_backend(loaded.model["model"], [2.5]) <= 1.0
    assert catboost is not None


def test_native_xgboost_roundtrip(tmp_path):
    pytest.importorskip("xgboost")
    from betdash.models.estimators import fit_backend, predict_backend

    estimator = fit_backend("xgboost", [[0.0], [1.0], [2.0], [3.0]], [0, 0, 1, 1])
    save_model_artifact(
        tmp_path,
        _artifact(
            backend_type="xgboost",
            model={"type": "xgboost", "model": estimator, "features": ["f"]},
        ),
    )

    loaded = load_model_artifact(
        tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1"
    )

    assert loaded is not None
    assert 0.0 <= predict_backend(loaded.model["model"], [2.5]) <= 1.0


def test_load_accepts_legacy_unsigned_format_1(tmp_path):
    import dataclasses
    import hashlib
    import json

    legacy = dataclasses.replace(_artifact(), format=1, backend_versions={}, schema_version=0)
    payload = pickle.dumps(legacy, protocol=5)
    artifact_path(tmp_path).write_bytes(payload)
    (tmp_path / "trainer_model.json").write_text(
        json.dumps(
            {
                "format": 1,
                "payload_sha256": hashlib.sha256(payload).hexdigest(),
                "sklearn_version": sklearn.__version__,
            }
        )
    )

    assert (
        load_model_artifact(tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1")
        is not None
    )


def test_load_accepts_legacy_pickle_without_new_fields(tmp_path):
    import dataclasses
    import hashlib
    import json

    # Format-1 pickles were created before backend_versions/schema_version existed.
    old = object.__new__(ModelArtifact)
    for name, value in dataclasses.asdict(_artifact()).items():
        if name in ("backend_versions", "schema_version"):
            continue
        object.__setattr__(old, name, tuple(value) if isinstance(value, list) else value)
    object.__setattr__(old, "format", 1)
    payload = pickle.dumps(old, protocol=5)
    artifact_path(tmp_path).write_bytes(payload)
    (tmp_path / "trainer_model.json").write_text(
        json.dumps(
            {
                "format": 1,
                "payload_sha256": hashlib.sha256(payload).hexdigest(),
                "sklearn_version": sklearn.__version__,
            }
        )
    )

    loaded = load_model_artifact(
        tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1"
    )
    assert loaded is not None
    assert loaded.backend_type == "logreg"
    assert not getattr(loaded, "backend_versions", None)


def test_empty_key_file_is_claimed(tmp_path):
    key_path = tmp_path / "isolated-keys" / "artifact-hmac.key"
    key_path.parent.mkdir(parents=True)
    key_path.touch()

    save_model_artifact(tmp_path / "signed", _artifact())

    assert key_path.read_bytes().strip()
    assert (
        load_model_artifact(
            tmp_path / "signed", rows_digest_value=rows_digest(ROWS), features_version="v1"
        )
        is not None
    )


def test_pickle_component_fallback_roundtrip(tmp_path):
    # tabpfn/lightgbm components serialize as signed component-level pickle.
    estimator = {"weights": [0.1, 0.2]}
    model = {"type": "tabpfn", "model": estimator, "features": ["f"]}
    save_model_artifact(tmp_path, _artifact(backend_type="tabpfn", model=model))

    loaded = load_model_artifact(
        tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1"
    )

    assert loaded is not None
    assert loaded.model["model"] == estimator


def test_load_rejects_unknown_backend_type(tmp_path):
    save_model_artifact(tmp_path, _artifact(backend_type="mystery"))
    assert (
        load_model_artifact(tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1")
        is None
    )


def test_load_rejects_backend_version_mismatch(tmp_path):
    save_model_artifact(tmp_path, _artifact(backend_versions={"sklearn": "0.0.1"}))
    assert (
        load_model_artifact(tmp_path, rows_digest_value=rows_digest(ROWS), features_version="v1")
        is None
    )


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
