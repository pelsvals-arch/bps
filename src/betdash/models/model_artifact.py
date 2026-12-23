"""Persist the fitted trainer model between worker restarts."""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import pickle
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sklearn

logger = logging.getLogger(__name__)

ARTIFACT_FORMAT: int = 1
ARTIFACT_MODEL_FILENAME = "trainer_model.pkl"
ARTIFACT_META_FILENAME = "trainer_model.json"
MAINTENANCE_REPORT_FILENAME = "trainer_maintenance_report.json"


@dataclass(frozen=True)
class ModelArtifact:
    """A fitted trainer model plus the identity it was fitted for."""

    features_version: str
    backend_type: str
    blend_components: tuple[str, ...]
    blend_weight: float
    model: dict[str, Any]
    rows_digest: str
    rows_count: int
    sklearn_version: str
    created_at: str
    source: str
    format: int = ARTIFACT_FORMAT


def rows_digest(processed_rows: Sequence[Mapping[str, Any]]) -> str:
    """Stable digest of the training rows a model was fitted on."""
    lines = sorted(
        f"{row.get('event_uid')}|{row.get('observed_at')}|{row.get('actual')}"
        for row in processed_rows
    )
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def artifact_path(checkpoint_dir: str | Path) -> Path:
    return Path(checkpoint_dir) / ARTIFACT_MODEL_FILENAME


def _meta_path(checkpoint_dir: str | Path) -> Path:
    return Path(checkpoint_dir) / ARTIFACT_META_FILENAME


def _report_path(checkpoint_dir: str | Path) -> Path:
    return Path(checkpoint_dir) / MAINTENANCE_REPORT_FILENAME


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    # Unique per writer: the hot worker and the maintenance process may
    # write the same artifact files concurrently.
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{os.urandom(8).hex()}.tmp")
    tmp.write_bytes(payload)
    os.replace(tmp, path)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    text = json.dumps(dict(payload), ensure_ascii=False, indent=2, default=str)
    _atomic_write_bytes(path, text.encode("utf-8"))


def _write_model_artifact(checkpoint_dir: str | Path, artifact: ModelArtifact) -> Path:
    directory = Path(checkpoint_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = artifact_path(directory)
    payload = pickle.dumps(artifact, protocol=5)
    _atomic_write_bytes(path, payload)
    metadata = {
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "format": artifact.format,
        "features_version": artifact.features_version,
        "backend_type": artifact.backend_type,
        "blend_components": list(artifact.blend_components),
        "blend_weight": artifact.blend_weight,
        "rows_digest": artifact.rows_digest,
        "rows_count": artifact.rows_count,
        "sklearn_version": artifact.sklearn_version,
        "created_at": artifact.created_at,
        "source": artifact.source,
    }
    _atomic_write_json(_meta_path(directory), metadata)
    return path


def _artifact_mtime_ns(checkpoint_dir: str | Path) -> int | None:
    try:
        return artifact_path(checkpoint_dir).stat().st_mtime_ns
    except OSError:
        return None


@contextmanager
def _artifact_lock(checkpoint_dir: str | Path):
    directory = Path(checkpoint_dir)
    directory.mkdir(parents=True, exist_ok=True)
    lock_path = artifact_path(directory).with_name(artifact_path(directory).name + ".lock")
    with lock_path.open("a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def save_model_artifact(
    checkpoint_dir: str | Path,
    artifact: ModelArtifact,
    *,
    require_unchanged: bool = False,
    expected_mtime_ns: int | None = None,
) -> Path | None:
    """Atomically persist the artifact pickle and its metadata sidecar.

    With ``require_unchanged``, refuse to replace an artifact changed by
    another writer since ``expected_mtime_ns``. The check and writes are
    serialized between cooperating hot/maintenance processes.
    """
    if not require_unchanged:
        return _write_model_artifact(checkpoint_dir, artifact)
    with _artifact_lock(checkpoint_dir):
        if _artifact_mtime_ns(checkpoint_dir) != expected_mtime_ns:
            return None
        return _write_model_artifact(checkpoint_dir, artifact)


def _load_pickle_cpu_mapped(path: Path) -> Any:
    """Load a pickle containing torch CUDA tensors onto CPU."""
    import io

    import torch

    class _CPUUnpickler(pickle.Unpickler):
        def find_class(self, module: str, name: str) -> Any:
            if module == "torch.storage" and name == "_load_from_bytes":

                def _load_from_bytes(b: bytes) -> Any:
                    return torch.load(io.BytesIO(b), map_location="cpu", weights_only=False)

                return _load_from_bytes
            return super().find_class(module, name)

    with path.open("rb") as handle:
        return _CPUUnpickler(handle).load()


def load_model_artifact(
    checkpoint_dir: str | Path,
    *,
    rows_digest_value: str,
    features_version: str,
) -> ModelArtifact | None:
    """Load the artifact when it matches the requested identity, else None."""
    path = artifact_path(checkpoint_dir)
    if not path.exists():
        logger.debug("No trainer model artifact at %s", path)
        return None
    try:
        with _artifact_lock(checkpoint_dir):
            if not path.exists():
                logger.debug("No trainer model artifact at %s", path)
                return None
            try:
                raw = path.read_bytes()
                meta = _read_sidecar_meta(checkpoint_dir)
                expected_digest = (meta or {}).get("payload_sha256")
                if expected_digest and hashlib.sha256(raw).hexdigest() != expected_digest:
                    logger.warning("artifact payload sha256 mismatch at %s; refusing", path)
                    return None
                artifact = pickle.loads(raw)
            except RuntimeError as exc:
                if "cuda" in str(exc).lower():
                    # Artifact may contain torch tensors saved on CUDA; load on CPU.
                    artifact = _load_pickle_cpu_mapped(path)
                else:
                    raise
        if not isinstance(artifact, ModelArtifact):
            raise TypeError(f"unexpected artifact type {type(artifact)!r}")
        if artifact.format != ARTIFACT_FORMAT:
            raise ValueError(f"unsupported artifact format {artifact.format}")
        if artifact.features_version != features_version:
            raise ValueError("artifact features version does not match")
        if artifact.rows_digest != rows_digest_value:
            raise ValueError("artifact rows digest does not match")
        if artifact.sklearn_version != sklearn.__version__:
            raise ValueError("artifact sklearn version does not match")
        return artifact
    except Exception:  # noqa: BLE001 - any bad artifact must not crash the worker
        logger.warning("Could not load trainer model artifact from %s", path, exc_info=True)
        return None


def _read_sidecar_meta(checkpoint_dir: str | Path) -> dict[str, Any] | None:
    try:
        meta = json.loads(_meta_path(checkpoint_dir).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return meta if isinstance(meta, dict) else None


def read_maintenance_report(checkpoint_dir: str | Path) -> dict[str, Any] | None:
    """Return the last maintenance report, or None when absent/corrupt."""
    try:
        payload = json.loads(_report_path(checkpoint_dir).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return payload if isinstance(payload, dict) else None


def write_maintenance_report(checkpoint_dir: str | Path, payload: Mapping[str, Any]) -> Path:
    """Atomically write the maintenance report."""
    directory = Path(checkpoint_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = _report_path(directory)
    _atomic_write_json(path, payload)
    return path
