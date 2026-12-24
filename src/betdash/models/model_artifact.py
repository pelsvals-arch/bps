"""Persist the fitted trainer model between worker restarts."""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import importlib.metadata
import io
import json
import logging
import os
import pickle
import secrets
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import sklearn

from betdash.models.estimators import AUTO_BACKEND_CANDIDATES

logger = logging.getLogger(__name__)

ARTIFACT_FORMAT: int = 3
ARTIFACT_SCHEMA_VERSION: int = 2
ARTIFACT_MODEL_FILENAME = "trainer_model.pkl"
ARTIFACT_META_FILENAME = "trainer_model.json"
MAINTENANCE_REPORT_FILENAME = "trainer_maintenance_report.json"
_LEGACY_HMAC_KEY_FILENAME = ".artifact_hmac.key"
_HMAC_ENV_VAR = "BETDASH_ARTIFACT_HMAC_KEY"
_HMAC_KEY_FILE_ENV_VAR = "BETDASH_ARTIFACT_KEY_FILE"
_HMAC_DOMAIN_V2 = b"betdash-model-artifact-v2\n"
_HMAC_DOMAIN_V3 = b"betdash-model-artifact-v3\n"
_NATIVE_SKLEARN_TYPES = ("logreg", "hist_gb")
KNOWN_BACKEND_TYPES: frozenset[str] = frozenset(
    (*AUTO_BACKEND_CANDIDATES, "xgboost", "lightgbm", "tabpfn", "constant", "blend_top2")
)
_BACKEND_PACKAGES: dict[str, str] = {
    "logreg": "scikit-learn",
    "hist_gb": "scikit-learn",
    "xgboost": "xgboost",
    "lightgbm": "lightgbm",
    "catboost": "catboost",
    "tabpfn": "tabpfn",
}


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
    backend_versions: dict[str, str] = field(default_factory=dict)
    schema_version: int = ARTIFACT_SCHEMA_VERSION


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


def _installed_backend_versions(
    backend_type: str, blend_components: Sequence[str]
) -> dict[str, str]:
    versions = {"sklearn": sklearn.__version__}
    for name in (backend_type, *blend_components):
        package = _BACKEND_PACKAGES.get(name)
        if not package or package == "scikit-learn":
            continue
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            continue
    return dict(sorted(versions.items()))


def _default_hmac_key_path() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "share"
    return base / "betdash" / "artifact-hmac.key"


def _read_key_file(path: Path) -> bytes | None:
    try:
        key = path.read_bytes().strip()
    except OSError:
        return None
    return key or None


def _create_key_file(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    key = secrets.token_hex(32).encode("ascii")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        existing = _read_key_file(path)
        if existing:
            return existing
        # Empty placeholder file (e.g. pre-created by ops tooling): claim it.
        fd = os.open(path, os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(key)
    return key


def _artifact_hmac_key(checkpoint_dir: str | Path, *, create: bool) -> bytes | None:
    """Local signing key, kept outside the artifact directory by default.

    Resolution order: ``BETDASH_ARTIFACT_HMAC_KEY`` value,
    ``BETDASH_ARTIFACT_KEY_FILE`` path, the per-user data path
    (``$XDG_DATA_HOME/betdash/artifact-hmac.key``), then the legacy
    ``checkpoint_dir/.artifact_hmac.key`` written by format 2 (read-only
    fallback so existing artifacts stay verifiable; never created here).
    Keeping the key outside ``checkpoint_dir`` means an attacker who can
    rewrite the artifact and sidecar still cannot re-sign them.
    """
    env_key = os.environ.get(_HMAC_ENV_VAR)
    if env_key:
        return env_key.encode("utf-8")
    env_file = os.environ.get(_HMAC_KEY_FILE_ENV_VAR)
    if env_file:
        path = Path(env_file).expanduser()
        key = _read_key_file(path)
        if key is not None:
            return key
        return _create_key_file(path) if create else None
    default_path = _default_hmac_key_path()
    key = _read_key_file(default_path)
    if key is not None:
        return key
    legacy_key = _read_key_file(Path(checkpoint_dir) / _LEGACY_HMAC_KEY_FILENAME)
    if legacy_key is not None:
        return legacy_key
    return _create_key_file(default_path) if create else None


def _artifact_signature(meta: Mapping[str, Any], payload: bytes, key: bytes) -> str:
    domain = _HMAC_DOMAIN_V3 if meta.get("format") == 3 else _HMAC_DOMAIN_V2
    canonical = json.dumps(
        {k: v for k, v in meta.items() if k != "signature_hmac"},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hmac.new(key, domain + canonical + b"\n" + payload, hashlib.sha256).hexdigest()


def _loads_pickle(raw: bytes) -> Any:
    """Unpickle bytes, mapping torch CUDA tensors to CPU like the legacy path."""
    try:
        return pickle.loads(raw)
    except RuntimeError as exc:
        if "cuda" not in str(exc).lower():
            raise
        import torch

        class _CPUUnpickler(pickle.Unpickler):
            def find_class(self, module: str, name: str) -> Any:
                if module == "torch.storage" and name == "_load_from_bytes":

                    def _load_from_bytes(b: bytes) -> Any:
                        return torch.load(io.BytesIO(b), map_location="cpu", weights_only=False)

                    return _load_from_bytes
                return super().find_class(module, name)

        return _CPUUnpickler(io.BytesIO(raw)).load()


def _encode_component(
    component: Any, files: dict[str, bytes], counter: list[int]
) -> dict[str, Any]:
    """Encode one model component to its native format where feasible.

    sklearn estimators go through skops, CatBoost through .cbm, XGBoost
    through its JSON booster format. tabpfn/lightgbm (quarantined or
    torch-backed) and unknown stub types fall back to a component-level
    pickle inside the HMAC-signed container.
    """
    if not isinstance(component, dict):
        name = f"components/{counter[0]}.bin"
        counter[0] += 1
        files[name] = pickle.dumps(component, protocol=5)
        return {"type": "__pickle__", "encoding": "pickle", "file": name}
    model_type = str(component.get("type") or "")
    if model_type == "constant":
        return {"type": "constant", "encoding": "json", "p": float(component["p"])}
    if model_type == "blend_top2":
        return {
            "type": "blend_top2",
            "components": [
                _encode_component(child, files, counter) for child in component.get("models") or []
            ],
        }
    estimator = component.get("model")
    features = [str(f) for f in component.get("features") or []]
    if estimator is None:
        return {"type": model_type, "encoding": "none", "features": features}
    name = f"components/{counter[0]}.bin"
    counter[0] += 1
    if model_type in _NATIVE_SKLEARN_TYPES:
        from skops.io import dump as skops_dump

        buffer = io.BytesIO()
        skops_dump(estimator, buffer)
        files[name] = buffer.getvalue()
        return {"type": model_type, "encoding": "skops", "features": features, "file": name}
    if model_type == "catboost":
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp) / "model.cbm"
            estimator.save_model(str(tmp_path), format="cbm")
            files[name] = tmp_path.read_bytes()
        return {"type": model_type, "encoding": "catboost-cbm", "features": features, "file": name}
    if model_type == "xgboost":
        files[name] = bytes(estimator.get_booster().save_raw(raw_format="json"))
        return {"type": model_type, "encoding": "xgboost-json", "features": features, "file": name}
    files[name] = pickle.dumps(estimator, protocol=5)
    return {"type": model_type, "encoding": "pickle", "features": features, "file": name}


def _decode_component(node: Mapping[str, Any], files: Mapping[str, bytes]) -> Any:
    model_type = str(node.get("type") or "")
    encoding = str(node.get("encoding") or "")
    if model_type == "constant" and encoding == "json":
        return {"type": "constant", "p": float(node["p"])}
    if model_type == "blend_top2":
        return {
            "type": "blend_top2",
            "models": [_decode_component(child, files) for child in node.get("components") or []],
        }
    features = [str(f) for f in node.get("features") or []]
    if encoding == "none":
        return {"type": model_type, "model": None, "features": features}
    raw = files[str(node["file"])]
    if encoding == "skops":
        from skops.io import get_untrusted_types
        from skops.io import load as skops_load

        untrusted = get_untrusted_types(data=raw)
        allowed = [t for t in untrusted if t.startswith("sklearn.")]
        if len(allowed) != len(untrusted):
            raise ValueError(f"refusing non-sklearn types in skops payload: {untrusted}")
        estimator = skops_load(io.BytesIO(raw), trusted=allowed)
    elif encoding == "catboost-cbm":
        from catboost import CatBoostClassifier

        estimator = CatBoostClassifier()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp) / "model.cbm"
            tmp_path.write_bytes(raw)
            estimator.load_model(str(tmp_path))
    elif encoding == "xgboost-json":
        from xgboost import XGBClassifier

        estimator = XGBClassifier()
        estimator.load_model(bytearray(raw))
    elif encoding == "pickle":
        estimator = _loads_pickle(raw)
    else:
        raise ValueError(f"unknown component encoding {encoding!r}")
    if model_type == "__pickle__":
        return estimator
    return {"type": model_type, "model": estimator, "features": features}


def _encode_payload_zip(artifact: ModelArtifact) -> bytes:
    files: dict[str, bytes] = {}
    node = _encode_component(artifact.model, files, [0])
    manifest = json.dumps({"format": 3, "model": node}, sort_keys=True).encode("utf-8")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", manifest)
        for name, data in sorted(files.items()):
            archive.writestr(name, data)
    return buffer.getvalue()


def _decode_payload_zip(raw: bytes) -> Any:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        files = {name: archive.read(name) for name in archive.namelist() if name != "manifest.json"}
    if manifest.get("format") != 3:
        raise ValueError(f"unsupported payload manifest format {manifest.get('format')!r}")
    return _decode_component(manifest["model"], files)


def _write_model_artifact(checkpoint_dir: str | Path, artifact: ModelArtifact) -> Path:
    directory = Path(checkpoint_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = artifact_path(directory)
    versions = artifact.backend_versions or _installed_backend_versions(
        artifact.backend_type, artifact.blend_components
    )
    if not artifact.backend_versions:
        artifact = replace(artifact, backend_versions=versions)
    payload = (
        _encode_payload_zip(artifact)
        if artifact.format == 3
        else pickle.dumps(artifact, protocol=5)
    )
    key = _artifact_hmac_key(directory, create=True)
    metadata: dict[str, Any] = {
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "format": artifact.format,
        "schema_version": artifact.schema_version,
        "features_version": artifact.features_version,
        "backend_type": artifact.backend_type,
        "blend_components": list(artifact.blend_components),
        "blend_weight": artifact.blend_weight,
        "rows_digest": artifact.rows_digest,
        "rows_count": artifact.rows_count,
        "sklearn_version": artifact.sklearn_version,
        "backend_versions": versions,
        "created_at": artifact.created_at,
        "source": artifact.source,
    }
    if key is not None:
        metadata["signature_hmac"] = _artifact_signature(metadata, payload, key)
    _atomic_write_json(_meta_path(directory), metadata)
    _atomic_write_bytes(path, payload)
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
                meta = _read_sidecar_meta(checkpoint_dir) or {}
                expected_digest = meta.get("payload_sha256")
                if expected_digest and hashlib.sha256(raw).hexdigest() != expected_digest:
                    logger.warning("artifact payload sha256 mismatch at %s; refusing", path)
                    return None
                meta_format = meta.get("format")
                if meta.get("signature_hmac") or meta_format in (2, 3):
                    key = _artifact_hmac_key(checkpoint_dir, create=False)
                    expected_signature = meta.get("signature_hmac")
                    if key is None or not isinstance(expected_signature, str):
                        logger.warning("artifact signature key missing at %s; refusing", path)
                        return None
                    actual_signature = _artifact_signature(meta, raw, key)
                    if not hmac.compare_digest(expected_signature, actual_signature):
                        logger.warning("artifact HMAC mismatch at %s; refusing", path)
                        return None
                    expected_schema = 2 if meta_format == 3 else 1
                    if meta.get("schema_version") != expected_schema:
                        logger.warning("artifact schema version unsupported at %s; refusing", path)
                        return None
                if meta_format == 3:
                    artifact = ModelArtifact(
                        features_version=str(meta.get("features_version") or ""),
                        backend_type=str(meta.get("backend_type") or ""),
                        blend_components=tuple(str(c) for c in meta.get("blend_components") or ()),
                        blend_weight=float(meta.get("blend_weight") or 0.0),
                        model=_decode_payload_zip(raw),
                        rows_digest=str(meta.get("rows_digest") or ""),
                        rows_count=int(meta.get("rows_count") or 0),
                        sklearn_version=str(meta.get("sklearn_version") or ""),
                        created_at=str(meta.get("created_at") or ""),
                        source=str(meta.get("source") or ""),
                        format=3,
                        backend_versions=dict(meta.get("backend_versions") or {}),
                        schema_version=int(meta.get("schema_version") or 0),
                    )
                else:
                    artifact = pickle.loads(raw)
            except RuntimeError as exc:
                if "cuda" in str(exc).lower():
                    # Artifact may contain torch tensors saved on CUDA; load on CPU.
                    artifact = _load_pickle_cpu_mapped(path)
                else:
                    raise
        if not isinstance(artifact, ModelArtifact):
            raise TypeError(f"unexpected artifact type {type(artifact)!r}")
        if artifact.format not in (1, 2, 3):
            raise ValueError(f"unsupported artifact format {artifact.format}")
        if artifact.backend_type not in KNOWN_BACKEND_TYPES:
            raise ValueError(f"unknown artifact backend type {artifact.backend_type!r}")
        # Format-1 pickles predate these fields, so defaults are essential.
        backend_versions = getattr(artifact, "backend_versions", None)
        if backend_versions and backend_versions != _installed_backend_versions(
            artifact.backend_type, artifact.blend_components
        ):
            raise ValueError("artifact backend versions do not match installed packages")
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
    except OSError, json.JSONDecodeError:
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
