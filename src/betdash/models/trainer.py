"""Resumable incremental trainer for baseline models."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import re
import resource
import threading
import time
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import sklearn
from apscheduler.schedulers.background import BackgroundScheduler

from betdash.analytics.calibration import (
    apply_blend,
    apply_market_calibration,
    calibration_group_counts,
    calibration_report,
    compare_calibration_methods,
    fit_blend_alpha,
    fit_market_calibration,
    kelly_fraction,
    market_comparison,
    market_group,
    migrate_calibration_checkpoint,
)
from betdash.analytics.edge_gate import gate_payload as edge_gate_payload
from betdash.analytics.holdout import (
    bootstrap_delta_ci,
    evaluate_holdout,
    segment_report,
    time_holdout,
)
from betdash.analytics.oof_performance import (
    calibration_holdout_metrics,
    oof_performance_report,
)
from betdash.config import Settings
from betdash.db.repository import Repository, Snapshot
from betdash.markets.consensus import consensus_prob
from betdash.models.backend_tuning import (
    DEFAULT_GRIDS,
    load_backend_tuning,
    save_backend_tuning,
    tune_backend,
)
from betdash.models.baseline import EloRating, GlickoRating, _welo_weight, score_margin
from betdash.models.estimators import (
    AUTO_BACKEND_CANDIDATES,
    BackendName,
    BackendPredictionError,
    available_backends,
    blend_pairs,
    blend_top_two,
    collect_backend_oof,
    fit_backend,
    predict_backend,
    scores_by_year,
)
from betdash.models.features import build_features
from betdash.models.model_artifact import (
    ModelArtifact,
    artifact_path,
    load_model_artifact,
    read_maintenance_report,
    rows_digest,
    save_model_artifact,
    write_maintenance_report,
)
from betdash.models.simulation_comparison import (
    compare_backends_by_simulation,
    summarize_backend_simulation,
)
from betdash.models.trainer_helpers import (
    _numeric_features,
    barnett_clarke_hold_rates,
    real_market_blend_pairs,
    stake_probability,
    walk_forward_windows,
)
from betdash.tennis.blend import blend_score_distributions, fit_blend_weight_from_repository
from betdash.tennis.dp import exact_score_distribution
from betdash.tennis.empirical_provider import empirical_provider_distribution
from betdash.tennis.markets import (
    ScoreAtom,
    canonical_tennis_market,
    market_probabilities_for_outcomes,
)
from betdash.tennis.markov import markov_score_distribution, point_probability_from_hold
from betdash.tennis.score import winner_side_with_source_fallback

if TYPE_CHECKING:
    from betdash.normalize.models import CanonicalEvent

logger = logging.getLogger(__name__)

FEATURES_VERSION = "baseline-v3"
TENNIS_ONLY_SPORT = "tennis"
ELO_PER_RANK_UNIT = 15.0
MARKET_PRIOR_MAX_AGE_HOURS = 6
MIN_EDGE_FOR_STAKE = 0.015
MIN_BACKEND_SAMPLES = 30
# Backend selection must clear a real evidence bar before it replaces logreg:
# enough OOF rows and a log-loss margin large enough not to chase fold noise.
MIN_BACKEND_SELECTION_SAMPLES = int(os.getenv("BETDASH_MIN_BACKEND_SELECTION_SAMPLES", "200"))
BACKEND_SELECTION_MARGIN = 0.02
MIN_BACKEND_TUNING_ROWS = 200
MIN_BACKEND_TUNING_DAYS = 28
BACKEND_TUNING_MAX_CONFIGS = 4
BACKEND_TUNING_MIN_IMPROVEMENT = 0.0005
# Without a market prior the calibrated probability has no external anchor,
# so shrink it towards 0.5 instead of trusting it fully.
NO_MARKET_CONFIDENCE_FACTOR = 0.9
HOLDOUT_BOOTSTRAP_RESAMPLES = 1000
HOLDOUT_BOOTSTRAP_SEED = 7
# An isotonic curve must earn its place: keep it only when it does not make
# out-of-sample log-loss meaningfully worse than the raw backend output.
CALIBRATION_HOLDOUT_TOLERANCE = 0.002
CALIBRATION_HOLDOUT_MIN_ROWS = 50


def _calibration_guard(
    delta_log_loss: float | None,
    holdout_rows: int,
    tolerance: float = CALIBRATION_HOLDOUT_TOLERANCE,
    min_rows: int = CALIBRATION_HOLDOUT_MIN_ROWS,
) -> dict[str, Any]:
    """Decide whether an OOS calibration curve is safe to ship."""
    if delta_log_loss is None or int(holdout_rows) < int(min_rows):
        return {
            "kept": True,
            "delta_log_loss_vs_raw": delta_log_loss,
            "reason": "insufficient_holdout",
        }
    if float(delta_log_loss) > float(tolerance):
        return {
            "kept": False,
            "delta_log_loss_vs_raw": float(delta_log_loss),
            "reason": "calibration_worsens_holdout_log_loss",
        }
    return {
        "kept": True,
        "delta_log_loss_vs_raw": float(delta_log_loss),
        "reason": "calibration_ok",
    }


def _select_calibration_methods(
    pairs_by_group: Mapping[str, Sequence[tuple[float, int]]],
    min_samples: int,
) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    """Pick a calibration method per market from expanding-fold OOF evidence."""
    methods: dict[str, str] = {}
    selection: dict[str, dict[str, Any]] = {}
    for group, pairs in pairs_by_group.items():
        report = compare_calibration_methods(pairs, min_samples=min_samples)
        selection[group] = {
            "n": report.get("n"),
            "best": report.get("best"),
            "clear": report.get("clear"),
            "reason": report.get("reason"),
        }
        best = report.get("best")
        methods[group] = (
            str(best) if report.get("clear") and isinstance(best, str) and best else "isotonic"
        )
    return methods, selection


TENNIS_MARKETS = frozenset(
    {
        "match_winner",
        "total_points",
        "total_games",
        "spread",
        "game_handicap",
        "set_handicap",
        "set_game_handicap",
    }
)
LINE_MARKETS = TENNIS_MARKETS - {"match_winner"}

# Score predictions in batches to avoid refitting the model on every row.
# With test_window=1 the trainer does O(n) model fits per step, which is
# impractical for large histories (especially with CatBoost).
DEFAULT_TEST_WINDOW = 25
# A fold with a handful of training rows measures the fitter, not the model.
# OOF starts only after this many embargo-filtered training rows.
MIN_OOF_TRAIN_ROWS = int(os.getenv("BETDASH_MIN_OOF_TRAIN_ROWS", "500"))
# Cheap walk-forward OOF reported from the hot contour uses only the most recent
# processed rows and the already-computed Elo/Glicko probabilities (which were
# computed before each result was folded into the ratings).  Bounded so one
# step never scans the whole training history.
CHEAP_OOF_ROWS = int(os.getenv("BETDASH_CHEAP_OOF_ROWS", "200"))
BACKEND_COMPARISON_RUN_INTERVAL = 10
# Keep the checkpoint bounded: only the most recent resolved events need
# their full feature dicts for warm-start metrics. All processed event uids
# are still remembered separately so nothing is trained twice.
MAX_PROCESSED_ROWS = 2000
# Bound one step's work when a large backlog of results arrives; the rest is
# picked up on the next poll because processed uids are persisted.
MAX_NEW_ROWS_PER_STEP = 200
# In-process cache of score distributions; they only depend on the event, the
# model probability and the run, not on the latest odds.
MAX_SCORE_CACHE_ENTRIES = 128
# Deferred events kept in the pending queue; farthest events are dropped first.
MAX_PENDING_PREDICTION_UIDS = 1000
MIN_SETTLED_CLV_SAMPLES = 30
MIN_POSITIVE_CLV_AVG = 0.0


def build_score_distribution_rows(
    event: CanonicalEvent,
    repo: Repository,
    p1_prob: float,
    model_run_id: str,
    observed_at: datetime,
    blend_weight: float | None = None,
    cached_results: Any | None = None,
) -> list[dict[str, Any]]:
    """Build empirical, Markov and blended score distributions for an event."""
    features = build_features(
        event,
        repo,
        as_of=observed_at,
        cached_results=cached_results,
    )
    p1, p2 = event.participant_ids[0], event.participant_ids[1]
    try:
        best_of = int(features.get("best_of") or 3)
    except TypeError, ValueError:
        best_of = 3
    if best_of not in (3, 5):
        best_of = 3
    target = {
        "surface": str(features.get("surface_name") or ""),
        "best_of": best_of,
        "tourney_level": "",
        "round": "",
        "elo_gap": (
            float(features.get("p1_elo_blend", 1500.0))
            - float(features.get("p2_elo_blend", 1500.0))
        )
        / ELO_PER_RANK_UNIT,
        "observed_at": str(event.start_at),
    }
    empirical = empirical_provider_distribution(repo, p1, p2, target)

    p1_hold, p2_hold = barnett_clarke_hold_rates(features)
    p1_point = point_probability_from_hold(p1_hold)
    p2_point = point_probability_from_hold(p2_hold)
    if best_of == 3:
        markov = exact_score_distribution(p1_point, p2_point, best_of=3)
    else:
        markov = markov_score_distribution(p1_point, p2_point, best_of=best_of)
    weight = 0.5 if blend_weight is None else min(1.0, max(0.0, float(blend_weight)))
    blended = blend_score_distributions(empirical, markov, weight)
    rows = []
    for provider, distribution in (
        ("empirical", empirical),
        ("markov", markov),
        ("blend", blended),
    ):
        rows.append(
            {
                "event_uid": event.event_uid,
                "model_run_id": model_run_id,
                "provider": provider,
                "observed_at": observed_at,
                "distribution": distribution,
                "p1_prob": float(p1_prob),
                "blend_weight": weight,
            }
        )
    return rows


@dataclass(frozen=True, slots=True)
class ModelRun:
    run_id: str
    features_version: str
    created_at: str


def _to_dt(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError, TypeError:
            return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


_JUNK_PARTICIPANT_RE = re.compile(
    r"^(?:name:)?\s*(?:\d+\s*[-–]?\s*(?:й|ый|ой)?\s*сет|set\s*\d+)\s*$",
    re.IGNORECASE,
)


def _is_junk_participant(value: str) -> bool:
    text = str(value or "").strip().lower()
    return bool(_JUNK_PARTICIPANT_RE.match(text))


def _event_has_junk_participants(event: Any) -> bool:
    parts = tuple(str(p) for p in (getattr(event, "participant_ids", None) or ()))
    return any(_is_junk_participant(p) for p in parts)


def _calibration_exposure(calibration: Mapping[str, Any], market: str) -> tuple[str | None, int]:
    """Market group and fitted sample count exposed on a prediction row."""
    group = market_group(market)
    entry = calibration.get(group) if group else None
    samples = 0
    if isinstance(entry, Mapping):
        try:
            samples = int(entry.get("n") or 0)
        except TypeError, ValueError:
            samples = 0
    return group or None, samples


class Trainer:
    """Incremental walk-forward trainer with atomic checkpoint resume."""

    def __init__(
        self,
        repo: Repository,
        settings: Settings,
        embargo: timedelta = timedelta(hours=4),
        heavy_work: bool = True,
    ):
        self.repo = repo
        self.settings = settings
        self.embargo = embargo
        self._heavy_work = heavy_work
        self._artifact_signature: tuple[Any, ...] | None = None
        self._artifact_mtime_ns: int | None = None
        self.checkpoint_dir = Path(settings.checkpoint_dir)
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
        self.checkpoint_path = self.checkpoint_dir / "trainer_checkpoint.json"
        self._lock = threading.Lock()
        self._step_run_lock = threading.Lock()
        self._scheduler: BackgroundScheduler | None = None
        self._stop_event = threading.Event()
        self._checkpoint_digest: str | None = None
        self._score_cache: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        self._pending_after_generation: list[str] = []
        self._elo: dict[str, EloRating] = {}
        self._glicko: dict[str, GlickoRating] = {}
        self._model: Any | None = None
        self._state: dict[str, Any] = {
            "last_run_id": None,
            "features_version": FEATURES_VERSION,
            "last_snapshot_id": 0,
            "last_result_id": 0,
            "runs": 0,
            "processed_event_uids": [],
            "processed_count": 0,
            "processed_rows": [],
        }
        self._load_checkpoint()

    @property
    def last_run_id(self) -> str | None:
        value = self._state.get("last_run_id")
        return str(value) if value else None

    def _stopped_run(self) -> ModelRun:
        """Return the current run without committing any partial step work."""
        return ModelRun(
            run_id=self.last_run_id or str(uuid4()),
            features_version=str(self._state.get("features_version") or FEATURES_VERSION),
            created_at=str(
                self._state.get("last_run_created_at")
                or datetime.now(UTC).isoformat(timespec="microseconds")
            ),
        )

    def _load_checkpoint(self) -> None:
        if not self.checkpoint_path.exists():
            return
        try:
            data = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
        except Exception:
            logger.warning(
                "Failed to read trainer checkpoint %s; starting fresh",
                self.checkpoint_path,
                exc_info=True,
            )
            return
        if not isinstance(data, dict):
            logger.warning("Trainer checkpoint is not a dict; starting fresh")
            return

        stored_version = data.get("features_version")
        if stored_version != FEATURES_VERSION:
            logger.warning(
                "Checkpoint features_version=%r != current %r; ratings and history will be reset",
                stored_version,
                FEATURES_VERSION,
            )
            data = {}

        self._state.update(data)
        self._state.setdefault("processed_event_uids", [])
        self._state.setdefault("processed_count", 0)
        self._state.setdefault("processed_rows", [])
        self._state["features_version"] = FEATURES_VERSION
        self._state["calibration_breakpoints"] = migrate_calibration_checkpoint(
            self._state.get("calibration_breakpoints")
        )
        self._trim_processed_rows()

        try:
            self._restore_ratings()
        except Exception:
            logger.exception("Failed to restore ratings from checkpoint; resetting ratings")
            self._elo = {}
            self._glicko = {}
        self._load_model_artifact()

    def _rows_digest(self) -> str:
        rows = self._state.get("processed_rows") or []
        return rows_digest(rows if isinstance(rows, list) else [])

    def _artifact_signature_value(self) -> tuple[Any, ...]:
        return (
            self._rows_digest(),
            str(self._state.get("model_backend") or ""),
            tuple(str(v) for v in (self._state.get("blend_components") or ())),
            float(self._state.get("blend_weight") or 0.0),
        )

    def _load_model_artifact(self) -> None:
        artifact = load_model_artifact(
            self.checkpoint_dir,
            rows_digest_value=self._rows_digest(),
            features_version=str(self._state.get("features_version") or FEATURES_VERSION),
        )
        if artifact is None:
            return
        # TabPFN artifacts can hang on this host (observed torch.cuda.synchronize()
        # deadlock during inference). Skip loading when TabPFN is explicitly set to CPU
        # or when CUDA is unavailable, so trainer falls back to a CPU-safe backend.
        if getattr(artifact, "backend_type", "") == "tabpfn":
            requested_device = str(
                getattr(self.settings, "tabpfn_device", "auto") or "auto"
            ).lower()
            if requested_device == "auto":
                try:
                    import torch

                    resolved = "cuda" if torch.cuda.is_available() else "cpu"
                except Exception:
                    resolved = "cpu"
            else:
                resolved = requested_device
            try:
                import torch

                cuda_ok = torch.cuda.is_available()
            except Exception:
                cuda_ok = False
            if resolved == "cpu" or not cuda_ok:
                logger.warning(
                    "Skipping TabPFN model artifact (tabpfn_device=%s, resolved=%s, cuda_ok=%s); "
                    "use a CPU-safe backend or set tabpfn_device=cuda after verifying stability",
                    requested_device,
                    resolved,
                    cuda_ok,
                )
                return
        with self._lock:
            self._model = artifact.model
            self._state["model_backend"] = artifact.backend_type
            self._state["blend_components"] = list(artifact.blend_components)
            self._state["blend_weight"] = artifact.blend_weight
            self._artifact_signature = self._artifact_signature_value()
            self._artifact_mtime_ns = self._artifact_mtime()

    def _artifact_mtime(self) -> int | None:
        try:
            return artifact_path(self.checkpoint_dir).stat().st_mtime_ns
        except OSError:
            return None

    def _reload_model_artifact_if_changed(self) -> bool:
        mtime = self._artifact_mtime()
        if mtime is None or mtime == self._artifact_mtime_ns:
            return False
        previous = self._model
        self._score_cache.clear()
        self._load_model_artifact()
        self._artifact_mtime_ns = mtime
        return self._model is not None and self._model is not previous

    def _save_model_artifact(self, source: str) -> Path | None:
        if self._model is None:
            return None
        signature = self._artifact_signature_value()
        path = artifact_path(self.checkpoint_dir)
        # Already up to date in memory; file may still exist from this/other process.
        # In-memory signature set but file missing: fall through and rewrite.
        if signature == self._artifact_signature and path.exists():
            self._artifact_mtime_ns = self._artifact_mtime()
            return path
        rows = self._state.get("processed_rows") or []
        artifact = ModelArtifact(
            features_version=str(self._state.get("features_version") or FEATURES_VERSION),
            backend_type=str(self._state.get("model_backend") or ""),
            blend_components=tuple(str(v) for v in (self._state.get("blend_components") or ())),
            blend_weight=float(self._state.get("blend_weight") or 0.0),
            model=self._model,
            rows_digest=signature[0],
            rows_count=len(rows) if isinstance(rows, list) else 0,
            sklearn_version=sklearn.__version__,
            created_at=datetime.now(UTC).isoformat(timespec="seconds"),
            source=source,
        )
        try:
            saved = save_model_artifact(
                self.checkpoint_dir,
                artifact,
                require_unchanged=True,
                expected_mtime_ns=self._artifact_mtime_ns,
            )
        except Exception:
            logger.exception("Could not save trainer model artifact")
            return None
        if saved is None:
            # Another writer changed the file. If it already matches what we trained,
            # treat as up-to-date instead of reporting a false failure.
            existing = load_model_artifact(
                self.checkpoint_dir,
                rows_digest_value=signature[0],
                features_version=str(self._state.get("features_version") or FEATURES_VERSION),
            )
            if existing is not None and self._artifact_signature_matches(existing, signature):
                self._artifact_signature = signature
                self._artifact_mtime_ns = self._artifact_mtime()
                return path
            return None
        self._artifact_signature = signature
        self._artifact_mtime_ns = self._artifact_mtime()
        return saved

    def _artifact_signature_matches(
        self, artifact: ModelArtifact, signature: tuple[str, str, tuple[str, ...], float]
    ) -> bool:
        return (
            artifact.rows_digest,
            artifact.backend_type,
            tuple(str(v) for v in artifact.blend_components),
            float(artifact.blend_weight),
        ) == signature

    def run_maintenance(self) -> dict[str, Any]:
        """Heavy refit for the maintenance contour: no DB or checkpoint writes."""
        started = time.perf_counter()
        maintenance_rows = list(self._state.get("processed_rows") or [])
        # Refresh labels from settled DB links (settlement bugs may have been fixed).
        linked_actuals = getattr(self.repo, "linked_result_actuals", None)
        if callable(linked_actuals):
            try:
                linked = linked_actuals()
                if not isinstance(linked, dict):
                    raise TypeError("expected dict from linked_result_actuals")
                changed = 0
                for row in maintenance_rows:
                    lr = linked.get(str(row.get("event_uid") or ""))
                    if isinstance(lr, dict) and lr.get("actual") in (0, 1):
                        want = int(lr["actual"])
                        if row.get("actual") != want:
                            row["actual"] = want
                            changed += 1
                if changed:
                    logger.warning("maintenance reconciled %s stale row actuals from DB", changed)
            except Exception:
                logger.debug("maintenance actual reconciliation skipped", exc_info=True)
        digest_before = rows_digest(maintenance_rows)
        errors: list[str] = []
        oof: Sequence[Any] = []
        wf: dict[str, Any] = {}
        try:
            oof = self._walk_forward_oof_rows(maintenance_rows)
            wf = self._walk_forward_summary_from_oof_rows(oof)
        except Exception:
            errors.append(traceback.format_exc())
        metrics: dict[str, Any] = {}
        model: Any = None
        try:
            model = self._fit_model(maintenance_rows, skip_comparison=False, record_state=True)
            self._model = model
            metrics = self._build_metrics(
                maintenance_rows, [], wf, oof_rows=oof, run_id="maintenance"
            )
        except Exception:
            errors.append(traceback.format_exc())
        artifact_written = False
        artifact_status = "no_model"
        artifact_save_path: str | None = None
        if model is not None:
            changed_on_disk = False
            checkpoint_unreadable = False
            if self.checkpoint_path.exists():
                try:
                    payload = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
                    disk_rows = payload.get("processed_rows") if isinstance(payload, dict) else None
                    changed_on_disk = rows_digest(disk_rows or []) != digest_before
                except Exception:
                    errors.append(traceback.format_exc())
                    checkpoint_unreadable = True
            if checkpoint_unreadable:
                logger.warning("Unreadable checkpoint during maintenance; skipping artifact save")
                artifact_status = "checkpoint_unreadable"
            else:
                if changed_on_disk:
                    # Worker may have advanced checkpoint while maintenance trained.
                    # The artifact is still valid for the rows we trained on (digest-bound).
                    logger.warning(
                        "Checkpoint changed during maintenance; saving artifact for trained rows digest"
                    )
                saved = self._save_model_artifact("maintenance")
                artifact_written = saved is not None
                artifact_save_path = str(saved) if saved is not None else None
                if artifact_written:
                    artifact_status = "written_or_up_to_date"
                else:
                    artifact_status = "save_failed_or_conflict"
        backend_type = self._state.get("model_backend")
        blend_components = self._state.get("blend_components")
        blend_weight = self._state.get("blend_weight")
        if isinstance(model, dict):
            backend_type = model.get("backend_type") or backend_type
            if model.get("blend_components") is not None:
                blend_components = model.get("blend_components")
            if model.get("blend_weight") is not None:
                blend_weight = model.get("blend_weight")
        settled_clv_summary: dict[str, Any] | None = None
        try:
            with self.repo.connection() as conn:
                rows_clv = conn.execute(
                    """
                    SELECT market, COUNT(*) as n, AVG(clv) as avg_clv
                    FROM prediction_outcomes
                    WHERE clv IS NOT NULL
                    GROUP BY market ORDER BY market
                    """
                ).fetchall()
            settled_clv_summary = {
                str(r[0]): {"n": int(r[1]), "avg_clv": (float(r[2]) if r[2] is not None else None)}
                for r in rows_clv
            }
        except Exception:
            logger.debug("maintenance: could not read settled CLV summary", exc_info=True)

        edge_verdict = metrics.get("edge_verdict") if isinstance(metrics, dict) else None
        gate = edge_gate_payload(edge_verdict, settled_clv_summary, min_n=MIN_SETTLED_CLV_SAMPLES)

        betting_training_report: dict[str, Any]
        try:
            from betdash.analytics.betting_training import matched_subset_report

            betting_training_report = matched_subset_report(
                self.repo,
                holdout_days=max(int(getattr(self.settings, "holdout_days", 60) or 60), 7),
            )
        except Exception:
            logger.debug("maintenance: matched-subset betting gate failed", exc_info=True)
            betting_training_report = {
                "gate": "NO_GO",
                "gate_reasons": ["matched_subset_report_failed"],
                "matched_matches": 0,
                "matched_pairs": 0,
                "cluster_count": 0,
            }

        report = {
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "duration_seconds": round(time.perf_counter() - started, 3),
            "peak_rss_kb": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
            "artifact_written": artifact_written,
            "artifact_status": artifact_status,
            "artifact_path": artifact_save_path,
            "artifact_source": "maintenance" if artifact_written else None,
            "backend_type": backend_type,
            "blend_components": blend_components,
            "blend_weight": blend_weight,
            "backend_comparison": self._state.get("backend_comparison"),
            "backend_selection": self._state.get("backend_selection"),
            "backend_simulation_summary": self._state.get("backend_simulation_summary"),
            "backend_simulation_config": self._state.get("backend_simulation_config"),
            "edge_verdict": edge_verdict,
            "clv_gate": gate["clv_gate"],
            "gate": gate["gate"],
            "gate_reasons": gate["gate_reasons"],
            "betting_training": betting_training_report,
            "metrics": metrics,
            "settled_clv": settled_clv_summary,
            "rows": len(maintenance_rows),
            "oof_rows": len(oof),
            "errors": errors,
        }
        write_maintenance_report(self.checkpoint_dir, report)
        return report

    def _trim_processed_rows(self) -> None:
        """Keep only the newest training rows; processed uids remain complete."""
        rows = self._state.get("processed_rows")
        if not isinstance(rows, list) or len(rows) <= MAX_PROCESSED_ROWS:
            return
        ordered = sorted(
            rows,
            key=lambda row: (
                _to_dt(row.get("event_start_at")) or datetime.min.replace(tzinfo=UTC),
                str(row.get("event_uid") or ""),
            ),
        )
        self._state["processed_rows"] = ordered[-MAX_PROCESSED_ROWS:]
        self._state["processed_count"] = len(self._state["processed_rows"])

    def _restore_ratings(self) -> None:
        elo_state = self._state.get("elo") or {}
        glicko_state = self._state.get("glicko") or {}
        self._elo = {}
        self._glicko = {}
        if isinstance(elo_state, dict):
            ratings = elo_state.get(TENNIS_ONLY_SPORT)
            if isinstance(ratings, dict):
                er = EloRating()
                er.ratings = {str(k): float(v) for k, v in ratings.items()}
                self._elo[TENNIS_ONLY_SPORT] = er
        if isinstance(glicko_state, dict):
            ratings = glicko_state.get(TENNIS_ONLY_SPORT)
            gr = GlickoRating()
            if isinstance(ratings, dict):
                for player, st in ratings.items():
                    if isinstance(st, dict):
                        gs = gr.get(str(player))
                        gs.rating = float(st.get("rating", gs.rating))
                        gs.rd = float(st.get("rd", gs.rd))
                self._glicko[TENNIS_ONLY_SPORT] = gr

    def _serialize_ratings(
        self,
        elo: dict[str, EloRating] | None = None,
        glicko: dict[str, GlickoRating] | None = None,
    ) -> None:
        elo = self._elo if elo is None else elo
        glicko = self._glicko if glicko is None else glicko
        tennis_elo = elo.get(TENNIS_ONLY_SPORT)
        tennis_glicko = glicko.get(TENNIS_ONLY_SPORT)
        self._state["elo"] = (
            {TENNIS_ONLY_SPORT: {k: float(v) for k, v in tennis_elo.ratings.items()}}
            if tennis_elo is not None
            else {}
        )
        self._state["glicko"] = (
            {
                TENNIS_ONLY_SPORT: {
                    k: {"rating": float(s.rating), "rd": float(s.rd)}
                    for k, s in tennis_glicko.ratings.items()
                }
            }
            if tennis_glicko is not None
            else {}
        )

    def _atomic_write_checkpoint(self) -> None:
        self._trim_processed_rows()
        self._serialize_ratings()
        payload = json.dumps(self._state, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        if digest == self._checkpoint_digest and self.checkpoint_path.exists():
            return
        tmp_path = self.checkpoint_path.with_name(self.checkpoint_path.name + ".tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, self.checkpoint_path)
        self._checkpoint_digest = digest

    def _watermarks(self) -> tuple[int, int]:
        with self.repo.connection() as conn:
            snap = conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM odds_snapshots").fetchone()
            res = conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM results").fetchone()
        return int(snap["m"] if snap else 0), int(res["m"] if res else 0)

    @staticmethod
    def _norm_pid(value: str) -> str:
        from betdash.normalize.registry import normalize_name

        text = str(value or "")
        for prefix in ("name:", "unresolved:", "ambiguous:", "resolved:"):
            if text.startswith(prefix):
                text = text[len(prefix) :]
                break
        return normalize_name(text)

    @staticmethod
    def _actual_for_event(event: Any, result: dict[str, Any]) -> int | None:
        parts = tuple(str(p) for p in (getattr(event, "participant_ids", None) or ()))
        if len(parts) != 2:
            return None
        p1, p2 = parts
        pa = str(result.get("participant_a") or "")
        pb = str(result.get("participant_b") or "")
        score = str(result.get("score") or "")
        comment = str(result.get("comment") or "")
        source = str(result.get("source") or "")
        side = winner_side_with_source_fallback(score, comment, source)
        if side is None:
            # Draws, empty or unparseable scores cannot produce a 0/1
            # label. Previously these were silently mapped to "p1 wins",
            # which trained the model on bogus targets.
            return None
        n1, n2, na, nb = (
            Trainer._norm_pid(p1),
            Trainer._norm_pid(p2),
            Trainer._norm_pid(pa),
            Trainer._norm_pid(pb),
        )
        if not all([n1, n2, na, nb]):
            return None
        if na == n1 and nb == n2:
            ordered = ("p1", "p2")
        elif na == n2 and nb == n1:
            ordered = ("p2", "p1")
        else:
            return None
        winner = ordered[0] if side == "left" else ordered[1]
        return 1 if winner == "p1" else 0

    def _event_decision_time(self, event_uid: str, start_at: datetime) -> datetime | None:
        return self._event_decision_times({event_uid: start_at}).get(event_uid)

    def _event_decision_times(self, event_starts: dict[str, datetime]) -> dict[str, datetime]:
        """Return latest valid pre-start observation per event in one batch query."""
        times_by_event: dict[str, list[datetime]] = {event_uid: [] for event_uid in event_starts}
        items = list(event_starts.items())
        batch_size = 500
        for offset in range(0, len(items), batch_size):
            chunk = items[offset : offset + batch_size]
            placeholders = ", ".join("?" for _ in chunk)
            with self.repo.connection() as conn:
                rows = conn.execute(
                    f"""
                    SELECT event_uid, observed_at, is_live
                    FROM odds_snapshots
                    WHERE event_uid IN ({placeholders})
                    """,
                    [event_uid for event_uid, _start_at in chunk],
                ).fetchall()
            for row in rows:
                event_uid = str(row["event_uid"])
                start_at = event_starts.get(event_uid)
                if start_at is None or bool(row["is_live"]):
                    continue
                observed_at = _to_dt(row["observed_at"])
                if observed_at is None or observed_at >= start_at:
                    continue
                times_by_event.setdefault(event_uid, []).append(observed_at)
        return {event_uid: max(times) for event_uid, times in times_by_event.items() if times}

    @staticmethod
    def _market_p1_from_snapshots(
        snapshots: list[Snapshot], start_at: datetime
    ) -> tuple[float | None, int]:
        """De-vigged p1 prior from fresh, non-live snapshots.

        Coverage counts independent sources: pari/fonbet/bettery are one feed
        and count once. Below one source the market prior is unusable and the
        model must stand on its own.
        """
        fresh: list[Snapshot] = []
        for snap in snapshots:
            if bool(getattr(snap, "is_live", False)):
                continue
            observed = _to_dt(getattr(snap, "observed_at", None))
            if observed is None or observed >= start_at:
                continue
            if (start_at - observed).total_seconds() > MARKET_PRIOR_MAX_AGE_HOURS * 3600:
                continue
            fresh.append(snap)
        prob, coverage = consensus_prob(fresh, "p1")
        if coverage < 1:
            return None, coverage
        return min(max(float(prob), 1e-6), 1 - 1e-6), coverage

    def _collect_new_rows(
        self,
        elo: dict[str, EloRating],
        glicko: dict[str, GlickoRating],
        processed_uids: set[str],
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        events = self.repo.events_for_resolution()
        results_dict = {str(row["event_uid"]): row for row in self.repo.results()}
        all_results = list(results_dict.values())
        linked_actuals = getattr(self.repo, "linked_result_actuals", None)
        linked_rows = linked_actuals() if callable(linked_actuals) else {}
        if not isinstance(linked_rows, dict):
            linked_rows = {}

        candidates: list[tuple[datetime, str, Any, dict[str, Any], int]] = []
        for event in events:
            if self._stop_event.is_set():
                break
            if event.event_uid in processed_uids:
                continue
            if _event_has_junk_participants(event):
                continue
            result = results_dict.get(event.event_uid)
            actual: int | None
            if result is not None:
                actual = self._actual_for_event(event, result)
            else:
                linked = linked_rows.get(str(event.event_uid))
                if linked is None:
                    continue
                parts = tuple(str(p) for p in (getattr(event, "participant_ids", None) or ()))
                if len(parts) != 2:
                    continue
                # The linker already established the pair; reuse its settled
                # label instead of requiring an exact raw-name match between
                # the bookmaker feed and the results feed.
                actual = int(linked["actual"])
                result = {
                    "event_uid": event.event_uid,
                    "participant_a": parts[0],
                    "participant_b": parts[1],
                    "score": str(linked.get("score") or ""),
                    "comment": "",
                    "source": "",
                }
            if actual is None:
                continue
            start_at = _to_dt(event.start_at)
            if start_at is None:
                continue
            candidates.append((start_at, event.event_uid, event, result, int(actual)))

        # Prefer candidates that can produce a market baseline (have odds
        # snapshots) so edge verdict becomes measurable sooner; keep
        # chronological order within the selected batch for rating updates.
        candidate_uids = [uid for _start_at, uid, _event, _result, _actual in candidates]
        snapshot_uids: set[str] = set()
        if candidate_uids:
            try:
                for offset in range(0, len(candidate_uids), 900):
                    chunk = candidate_uids[offset : offset + 900]
                    placeholders = ", ".join("?" for _ in chunk)
                    with self.repo.connection(read_only=True) as conn:
                        rows = conn.execute(
                            f"SELECT DISTINCT event_uid FROM odds_snapshots WHERE event_uid IN ({placeholders})",
                            chunk,
                        ).fetchall()
                    snapshot_uids.update(str(r["event_uid"]) for r in rows)
            except Exception:
                snapshot_uids = set()

        def _priority(c):
            start_at, uid = c[0], c[1]
            has_snapshots = uid in snapshot_uids
            return (0 if has_snapshots else 1, start_at, uid)

        tennis_candidates = [
            candidate for candidate in candidates if str(candidate[2].sport) == TENNIS_ONLY_SPORT
        ]
        prioritized = sorted(tennis_candidates, key=_priority)
        relevant_candidates = prioritized if limit is None else prioritized[: max(1, int(limit))]
        # Preserve chronological order within the selected batch so Elo/Glicko
        # updates are applied in time order.
        relevant_candidates = sorted(relevant_candidates, key=lambda x: (x[0], x[1]))
        relevant_uids = {
            event_uid for _start_at, event_uid, _event, _result, _actual in relevant_candidates
        }
        event_starts = {
            event_uid: start_at
            for start_at, event_uid, event, _result, _actual in relevant_candidates
        }
        decision_times = self._event_decision_times(event_starts) if event_starts else {}
        new_rows: list[dict[str, Any]] = []
        for start_at, _uid, event, result, actual in candidates:
            if self._stop_event.is_set():
                break
            if str(event.sport) != TENNIS_ONLY_SPORT:
                continue
            if event.event_uid not in relevant_uids:
                continue
            observed_at = decision_times.get(event.event_uid)
            if observed_at is None:
                observed_at = start_at - timedelta(minutes=1)
            sport = TENNIS_ONLY_SPORT
            p1 = event.participant_ids[0] if len(event.participant_ids) > 0 else ""
            p2 = event.participant_ids[1] if len(event.participant_ids) > 1 else ""

            er = elo.setdefault(sport, EloRating())
            gr = glicko.setdefault(sport, GlickoRating())

            features = build_features(
                event, self.repo, as_of=observed_at, cached_results=all_results
            )
            features["elo_p1"] = float(er.probability(p1, p2)) if p1 and p2 else 0.5
            features["glicko_p1"] = float(gr.probability(p1, p2)) if p1 and p2 else 0.5

            winner_snaps = [
                s
                for s in self.repo.last_snapshots(event.event_uid)
                if str(getattr(s, "market", "")) == "match_winner"
            ]
            market_p1, market_coverage = self._market_p1_from_snapshots(winner_snaps, start_at)
            offered_odds = max(
                (
                    float(s.odds_decimal)
                    for s in winner_snaps
                    if str(getattr(s, "outcome", "")) == "p1"
                    and not bool(getattr(s, "is_live", False))
                    and (dt := _to_dt(getattr(s, "observed_at", None))) is not None
                    and dt < start_at
                    and (start_at - dt).total_seconds() <= MARKET_PRIOR_MAX_AGE_HOURS * 3600
                ),
                default=None,
            )

            score_raw = str(result.get("score") or "")
            pa = Trainer._norm_pid(str(result.get("participant_a") or ""))
            pb = Trainer._norm_pid(str(result.get("participant_b") or ""))
            n1, n2 = Trainer._norm_pid(p1), Trainer._norm_pid(p2)
            actual_score = score_raw
            if pa == n2 and pb == n1:
                actual_score = re.sub(
                    r"(\d+)\s*[-–—:]\s*(\d+)",
                    lambda m: f"{m.group(2)}-{m.group(1)}",
                    score_raw,
                )
            new_rows.append(
                {
                    "event_uid": event.event_uid,
                    "sport": sport,
                    "observed_at": observed_at,
                    "event_start_at": start_at,
                    "features": features,
                    "actual": int(actual),
                    "actual_score": actual_score,
                    "p1": p1,
                    "p2": p2,
                    "market_p1": market_p1,
                    "market_coverage": market_coverage,
                    "offered_odds": offered_odds,
                }
            )
            if p1 and p2:
                weight = _welo_weight(score_margin(str(result.get("score") or "")))
                er.update(p1, p2, float(actual), weight=weight)
                gr.update(p1, p2, float(actual))
            if limit is not None and len(new_rows) >= limit:
                break
        return new_rows

    def _fit_fold_model(self, rows: list[dict[str, Any]]) -> Any:
        """Cheap per-fold model for walk-forward OOF.

        Unlike `_fit_model`, this never runs backend comparison or
        simulation. Walk-forward calls this O(n) times; running the
        expensive `collect_backend_oof` + simulation inside every fold
        was O(n^2) and hung the trainer on real histories.
        """
        if not rows:
            return None
        numeric = [_numeric_features(r["features"]) for r in rows]
        feature_names = sorted({k for row in numeric for k in row})
        X = [[row.get(k, 0.0) for k in feature_names] for row in numeric]
        y = [int(r["actual"]) for r in rows]
        try:
            model = fit_backend("logreg", X, y)
        except Exception:
            logger.debug("fold logreg failed", exc_info=True)
            if len(set(y)) < 2:
                return {"type": "constant", "p": sum(y) / len(y), "features": feature_names}
            return None
        if isinstance(model, dict) and model.get("type") == "constant":
            return {
                "type": "constant",
                "p": model.get("p", sum(y) / len(y)),
                "features": feature_names,
            }
        return {"type": "logreg", "model": model, "features": feature_names}

    @staticmethod
    def _should_compare_backends(runs: int, selected_backend: str | None) -> bool:
        return selected_backend is None or runs % BACKEND_COMPARISON_RUN_INTERVAL == 0

    def _comparison_enabled(self) -> bool:
        """Backend comparison is expensive and belongs to the heavy contour only."""
        return self._heavy_work and self._should_compare_backends(
            int(self._state.get("runs") or 0), self._state.get("model_backend")
        )

    def _tag_backend_comparison(
        self, comparison: Mapping[str, Any] | None, now: datetime
    ) -> dict[str, Any] | None:
        """Attach provenance and staleness to a backend comparison payload."""
        if not comparison:
            return None
        report = read_maintenance_report(self.checkpoint_dir) or {}
        generated_at = report.get("created_at")
        stale = True
        if generated_at is not None:
            parsed = _to_dt(str(generated_at))
            stale = parsed is None or parsed < now - timedelta(days=7)
        if stale:
            logger.warning("backend comparison is stale (generated_at=%s)", generated_at)
        return {
            **comparison,
            "_meta": {
                "source": "maintenance" if report else "worker",
                "generated_at": generated_at,
                "stale": stale,
            },
        }

    def _fit_model(
        self,
        rows: list[dict[str, Any]],
        *,
        skip_comparison: bool = False,
        preferred_backend: str | None = None,
        record_state: bool = True,
    ) -> Any:
        if not rows:
            return None
        numeric = [_numeric_features(r["features"]) for r in rows]
        feature_names = sorted({k for row in numeric for k in row})
        X = [[row.get(k, 0.0) for k in feature_names] for row in numeric]
        y = [int(r["actual"]) for r in rows]
        requested = str(getattr(self.settings, "model_backend", "auto") or "auto")
        fit_errors: dict[str, str] = {}
        fallback_to_backend = False
        # Explicit tabpfn request only. `auto` must run backend comparison/selection
        # (Track B) so production gets a measured, reproducible sklearn backend.
        use_tabpfn = self.settings.enable_tabpfn and requested == "tabpfn"
        if use_tabpfn:
            try:
                from tabpfn import TabPFNClassifier

                from betdash.models.estimators import _tabpfn_version

                if len(set(y)) >= 2:
                    import torch

                    requested_device = str(
                        getattr(self.settings, "tabpfn_device", "cpu") or "cpu"
                    ).lower()
                    if requested_device == "auto":
                        requested_device = "cuda" if torch.cuda.is_available() else "cpu"
                    classifier = TabPFNClassifier.create_default_for_version(
                        _tabpfn_version(self.settings.tabpfn_model_version),
                        model_path=self.settings.tabpfn_model_path or "auto",
                        device=requested_device,
                    )
                    classifier.fit(X, y)
                    if record_state:
                        self._state["model_backend"] = "tabpfn"
                        if not skip_comparison:
                            self._state["backend_comparison"] = {}
                    return {"type": "tabpfn", "model": classifier, "features": feature_names}
            except Exception as exc:
                logger.exception("TabPFN training failed; falling back to available backend")
                fit_errors["tabpfn"] = f"{type(exc).__name__}: {exc}"[:500]
                fallback_to_backend = True

        if fallback_to_backend:
            if len(set(y)) < 2:
                return {"type": "constant", "p": sum(y) / len(y), "features": feature_names}
            # Same pipeline as estimators.fit_backend(): scale first so lbfgs converges reliably.
            from sklearn.linear_model import LogisticRegression
            from sklearn.pipeline import Pipeline
            from sklearn.preprocessing import StandardScaler

            model = Pipeline(
                [
                    ("scale", StandardScaler()),
                    ("model", LogisticRegression(max_iter=1000)),
                ]
            )
            model.fit(X, y)
            if record_state:
                self._state["backend_selection"] = {
                    "selected": "logreg",
                    "reason": "tabpfn_failed",
                    "fallback_reason": fit_errors["tabpfn"],
                    "fit_errors": dict(fit_errors),
                    "n": 0,
                    "log_loss": None,
                    "brier": None,
                    "margin": None,
                }
            return {"type": "logreg", "model": model, "features": feature_names}

        comparison: dict[str, dict[str, Any]] = {}
        candidates: list[str] = []
        if requested == "auto" and not skip_comparison:
            names: list[BackendName] = [
                name for name in available_backends() if name in AUTO_BACKEND_CANDIDATES
            ]
            # Backend selection never sees the time holdout: it is reserved
            # for the A/B report in scripts/ab_backends.py.
            _holdout_days = int(getattr(self.settings, "holdout_days", 60) or 0)
            selection_rows, _holdout_rows = time_holdout(rows, days=_holdout_days)
            if len(rows) >= 5 and (
                not _holdout_rows
                or not selection_rows
                or len(_holdout_rows) < 20
                or len(selection_rows) < 20
            ):
                _cut = max(1, int(len(rows) * 0.8))
                _cut = min(_cut, len(rows) - 1)
                selection_rows, _holdout_rows = rows[:_cut], rows[_cut:]
            oof_by_backend = (
                collect_backend_oof(
                    selection_rows,
                    names,
                    window=DEFAULT_TEST_WINDOW,
                    embargo=self.embargo,
                    min_train_rows=MIN_OOF_TRAIN_ROWS,
                    errors=fit_errors,
                )
                if selection_rows
                else {}
            )
            for name, pairs in oof_by_backend.items():
                n = len(pairs)
                if n:
                    brier = sum((min(max(p, 1e-12), 1 - 1e-12) - a) ** 2 for p, a, _ in pairs) / n
                    log_loss = (
                        -sum(
                            (a * math.log(min(max(p, 1e-12), 1 - 1e-12)))
                            + ((1 - a) * math.log(1 - min(max(p, 1e-12), 1 - 1e-12)))
                            for p, a, _ in pairs
                        )
                        / n
                    )
                else:
                    brier = log_loss = math.nan
                comparison[name] = {"n": n, "brier": brier, "log_loss": log_loss}
            blend = blend_top_two(
                {name: pairs for name, pairs in oof_by_backend.items() if name not in fit_errors},
                min_samples=MIN_BACKEND_SAMPLES,
            )
            if blend is not None:
                comparison["blend_top2"] = blend
            if record_state:
                self._state["backend_comparison_by_year"] = {
                    name: {str(year): scores for year, scores in years.items()}
                    for name, years in scores_by_year(oof_by_backend).items()
                }
            simulation_oof = dict(oof_by_backend)
            if blend is not None:
                components = [str(component) for component in (blend.get("components") or [])]
                if len(components) == 2:
                    blended_pairs = blend_pairs(
                        oof_by_backend[components[0]], oof_by_backend[components[1]]
                    )
                    if blended_pairs:
                        simulation_oof["blend_top2"] = blended_pairs
            try:
                sim_config = {
                    "simulations": max(
                        100, int(getattr(self.settings, "simulation_comparison_simulations", 2000))
                    ),
                    "seed": int(getattr(self.settings, "simulation_comparison_seed", 7)),
                }
                simulation = compare_backends_by_simulation(
                    simulation_oof,
                    repo=self.repo,
                    blend_weight=float(self._state.get("blend_weight", 0.5)),
                    simulations=sim_config["simulations"],
                    seed=sim_config["seed"],
                )
                for name, sim in simulation.items():
                    comparison.setdefault(name, {})["simulation"] = sim
                if record_state:
                    self._state["backend_simulation_summary"] = summarize_backend_simulation(
                        simulation
                    )
                    self._state["backend_simulation_config"] = sim_config
            except Exception:
                logger.exception("backend simulation comparison failed")
                if record_state:
                    self._state["backend_simulation_summary"] = {}
                    self._state["backend_simulation_config"] = {}
            scored = sorted(
                (
                    float(scores["log_loss"]),
                    float(scores.get("brier", math.inf)),
                    -int(scores.get("n") or 0),
                    name,
                )
                for name, scores in comparison.items()
                if name not in fit_errors
                and math.isfinite(float(scores.get("log_loss", math.nan)))
                and int(scores.get("n") or 0) >= MIN_BACKEND_SELECTION_SAMPLES
            )
            selection: dict[str, Any] = {
                "selected": "logreg",
                "reason": "insufficient_samples",
                "fallback_reason": "insufficient_samples",
                "fit_errors": dict(fit_errors),
                "n": 0,
                "log_loss": None,
                "brier": None,
                "margin": None,
            }
            if scored:
                best_ll, best_brier, _neg_n, best_name = scored[0]
                logreg_entry = comparison.get("logreg") or {}
                logreg_ll = float(logreg_entry.get("log_loss", math.nan))
                selection.update(
                    {
                        "selected": best_name,
                        "reason": "best_oof",
                        "fallback_reason": None,
                        "n": int((comparison.get(best_name) or {}).get("n") or 0),
                        "log_loss": best_ll,
                        "brier": best_brier if math.isfinite(best_brier) else None,
                    }
                )
                if best_name != "logreg":
                    if not math.isfinite(logreg_ll):
                        selection["reason"] = "no_logreg_baseline"
                        selection["fallback_reason"] = "no_logreg_baseline"
                    elif best_ll + BACKEND_SELECTION_MARGIN < logreg_ll:
                        selection["margin"] = round(logreg_ll - best_ll, 4)
                    else:
                        selection.update(
                            {
                                "selected": "logreg",
                                "reason": "kept_logreg_margin",
                                "fallback_reason": "kept_logreg_margin",
                                "n": int(logreg_entry.get("n") or 0),
                                "log_loss": logreg_ll,
                                "brier": float(logreg_entry.get("brier", math.nan))
                                if math.isfinite(float(logreg_entry.get("brier", math.nan)))
                                else None,
                                "margin": round(logreg_ll - best_ll, 4),
                            }
                        )
                else:
                    selection["n"] = int(logreg_entry.get("n") or 0)
                    selection["log_loss"] = logreg_ll if math.isfinite(logreg_ll) else best_ll
                    selection["brier"] = (
                        float(logreg_entry.get("brier", best_brier))
                        if math.isfinite(float(logreg_entry.get("brier", best_brier)))
                        else None
                    )
            if fit_errors and selection["fallback_reason"] is None:
                selection["fallback_reason"] = "candidate_fit_errors"
            if record_state:
                self._state["backend_selection"] = selection
            selected = str(selection["selected"])
            ranked = [name for _, _, _, name in sorted(scored)]
            candidates = [selected] + [name for name in ranked if name != selected]
            candidates.extend(name for name in ("logreg",) if name not in candidates)
            if record_state:
                self._maybe_tune_backends(selection_rows, comparison)
        elif requested == "auto":
            candidates = [preferred_backend] if preferred_backend else ["logreg"]
            if "logreg" not in candidates:
                candidates.append("logreg")
        else:
            candidates = [requested, "logreg"]

        for name in candidates:
            if name == "blend_top2":
                components = [
                    str(component)
                    for component in (comparison.get("blend_top2", {}).get("components") or [])
                ]
                if not components:
                    stored = self._state.get("blend_components")
                    if isinstance(stored, list):
                        components = [str(component) for component in stored]
                fitted: list[dict[str, Any]] = []
                try:
                    for component in components:
                        estimator = fit_backend(
                            component,  # type: ignore[arg-type]
                            X,
                            y,
                            model_path=self.settings.tabpfn_model_path
                            if component == "tabpfn"
                            else None,
                            model_version=self.settings.tabpfn_model_version,
                        )
                        if isinstance(estimator, dict) and estimator.get("type") == "constant":
                            fitted.append(
                                {
                                    "type": "constant",
                                    "p": float(estimator["p"]),
                                    "features": feature_names,
                                }
                            )
                        else:
                            fitted.append(
                                {
                                    "type": component,
                                    "model": estimator,
                                    "features": feature_names,
                                }
                            )
                except Exception as exc:
                    logger.warning("Trainer blend component failed; trying next", exc_info=True)
                    fit_errors[f"blend_top2:{component}"] = f"{type(exc).__name__}: {exc}"[:500]
                    continue
                if len(fitted) < 2:
                    continue
                if record_state:
                    self._state["model_backend"] = "blend_top2"
                    self._state["blend_components"] = components
                    if isinstance(self._state.get("backend_selection"), dict):
                        self._state["backend_selection"]["fit_errors"] = dict(fit_errors)
                    if not skip_comparison:
                        self._state["backend_comparison"] = comparison
                return {
                    "type": "blend_top2",
                    "models": fitted,
                    "features": feature_names,
                }
            try:
                model = fit_backend(
                    name,  # type: ignore[arg-type]
                    X,
                    y,
                    model_path=self.settings.tabpfn_model_path if name == "tabpfn" else None,
                    model_version=self.settings.tabpfn_model_version,
                )
            except Exception as exc:
                logger.warning("Trainer backend %s failed; trying fallback", name, exc_info=True)
                fit_errors[name] = f"{type(exc).__name__}: {exc}"[:500]
                continue
            backend_type = str(model.get("type")) if isinstance(model, dict) else name
            if record_state:
                self._state["model_backend"] = backend_type
                if isinstance(self._state.get("backend_selection"), dict):
                    self._state["backend_selection"]["fit_errors"] = dict(fit_errors)
                if not skip_comparison:
                    self._state["backend_comparison"] = comparison
            if isinstance(model, dict) and model.get("type") == "constant":
                # fit_backend returns a bare constant dict for single-class data;
                # unwrap it so _predict_with_model sees top-level "p".
                return {
                    "type": "constant",
                    "p": float(model["p"]),
                    "features": feature_names,
                }
            return {
                "type": backend_type,
                "model": model,
                "features": feature_names,
            }
        if record_state:
            self._state["model_backend"] = None
            if "backend_selection" in self._state and isinstance(
                self._state["backend_selection"], dict
            ):
                self._state["backend_selection"].update(
                    {
                        "selected": None,
                        "reason": "all_candidates_failed",
                        "fallback_reason": "all_candidates_failed",
                        "fit_errors": dict(fit_errors),
                    }
                )
            else:
                self._state["backend_selection"] = {
                    "selected": None,
                    "reason": "all_candidates_failed",
                    "fallback_reason": "all_candidates_failed",
                    "fit_errors": dict(fit_errors),
                    "n": 0,
                    "log_loss": None,
                    "brier": None,
                    "margin": None,
                }
            if not skip_comparison:
                self._state["backend_comparison"] = comparison
        return None

    @staticmethod
    def _spread_sample(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        """Pick at most ``limit`` rows spread evenly across the ordered history.

        Taking only the newest rows collapses the walk-forward folds into a few
        days and makes tuning meaningless, so keep both ends of the range.
        """
        total = len(rows)
        if limit <= 0 or total <= limit:
            return list(rows)
        if limit == 1:
            return [rows[-1]]
        step = (total - 1) / (limit - 1)
        return [rows[round(index * step)] for index in range(limit)]

    def _maybe_tune_backends(
        self,
        rows: list[dict[str, Any]],
        comparison: dict[str, dict[str, Any]],
    ) -> None:
        """Tune the best tunable backend once per refresh window (heavy path only).

        The built-in defaults are tiny; this explores a bounded grid on the
        most recent selection rows and stores the winner next to the database.
        ``fit_backend`` then applies it to every later fit.
        """
        if not getattr(self.settings, "backend_tuning_enabled", False):
            return
        scored = [
            (float(scores.get("log_loss", math.inf)), name)
            for name, scores in comparison.items()
            if name in DEFAULT_GRIDS
            and math.isfinite(float(scores.get("log_loss", math.nan)))
            and int(scores.get("n") or 0) >= MIN_BACKEND_SAMPLES
        ]
        if not scored:
            self._state["backend_tuning"] = {"saved": False, "reason": "no eligible backend"}
            return
        backend = min(scored)[1]
        path = Path(self.settings.db_path).parent / "backend_tuning.json"
        days = max(int(getattr(self.settings, "backend_tuning_refresh_days", 7) or 0), 0)
        existing = load_backend_tuning(path)
        if existing is not None and existing.get("backend") == backend and days > 0:
            try:
                age_days: float | None = (time.time() - path.stat().st_mtime) / 86400
            except OSError:
                age_days = None
            if age_days is None or age_days < days:
                self._state["backend_tuning"] = {
                    "backend": backend,
                    "saved": False,
                    "reason": f"fresh config reused ({age_days if age_days is not None else 0:.1f}d < {days}d)",
                }
                return
        ordered = sorted(
            rows,
            key=lambda row: (
                _to_dt(row.get("event_start_at")) or datetime.min.replace(tzinfo=UTC),
                str(row.get("event_uid") or ""),
            ),
        )
        dated = [row for row in ordered if _to_dt(row.get("event_start_at")) is not None]
        if dated:
            ordered = dated
        stamps = [
            stamp
            for stamp in (_to_dt(row.get("event_start_at")) for row in rows)
            if stamp is not None
        ]
        span_days = (max(stamps) - min(stamps)).days if len(stamps) >= 2 else 0
        min_days = max(int(getattr(self.settings, "backend_tuning_min_days", 0) or 0), 0)
        if min_days and span_days < min_days:
            self._state["backend_tuning"] = {
                "backend": backend,
                "saved": False,
                "reason": f"history too short ({span_days}d < {min_days}d)",
            }
            return
        limit = max(int(getattr(self.settings, "backend_tuning_rows_limit", 1500) or 0), 0)
        sample = self._spread_sample(ordered, limit) if limit else ordered
        if len(sample) < MIN_BACKEND_TUNING_ROWS:
            self._state["backend_tuning"] = {
                "backend": backend,
                "saved": False,
                "reason": f"not enough rows ({len(sample)} < {MIN_BACKEND_TUNING_ROWS})",
            }
            return
        try:
            report = tune_backend(
                sample,
                backend,
                window=5,
                embargo=self.embargo,
                max_configs=BACKEND_TUNING_MAX_CONFIGS,
                min_samples=MIN_BACKEND_SAMPLES,
            )
        except Exception:
            logger.exception("backend tuning failed")
            self._state["backend_tuning"] = {
                "backend": backend,
                "saved": False,
                "reason": "tuning failed",
            }
            return
        summary: dict[str, Any] = {
            "backend": backend,
            "rows": len(sample),
            "baseline": report.get("baseline"),
            "best": report.get("best"),
            "improvement": report.get("improvement"),
            "saved": False,
        }
        improvement = report.get("improvement")
        if (
            report.get("best") is None
            or improvement is None
            or float(improvement) < BACKEND_TUNING_MIN_IMPROVEMENT
        ):
            summary["reason"] = "improvement below threshold"
            self._state["backend_tuning"] = summary
            return
        try:
            save_backend_tuning(report, path)
        except Exception:
            logger.exception("could not persist backend tuning")
            summary["reason"] = "save failed"
            self._state["backend_tuning"] = summary
            return
        summary["saved"] = True
        self._state["backend_tuning"] = summary

    @staticmethod
    def _predict_with_model(model: Any, features: dict[str, float]) -> float:
        if not isinstance(model, dict):
            raise BackendPredictionError(f"invalid model object: {type(model).__name__}")
        model_type = model.get("type")
        if model_type == "constant":
            try:
                prob = float(model["p"])
            except (KeyError, TypeError, ValueError) as exc:
                raise BackendPredictionError(f"invalid constant model: {exc}") from exc
            if not math.isfinite(prob):
                raise BackendPredictionError("constant probability is not finite")
            return min(max(prob, 1e-6), 1 - 1e-6)
        if model_type == "blend_top2":
            components = model.get("models") or []
            if not components:
                raise BackendPredictionError("blend_top2 has no components")
            probabilities = [
                Trainer._predict_with_model(component, features) for component in components
            ]
            return min(max(sum(probabilities) / len(probabilities), 1e-6), 1 - 1e-6)
        if model_type in {
            "logreg",
            "hist_gb",
            "xgboost",
            "lightgbm",
            "catboost",
            "tabpfn",
        }:
            try:
                names = model["features"]
                clf = model["model"]
            except (KeyError, TypeError) as exc:
                raise BackendPredictionError(
                    f"{model_type} model missing features or estimator"
                ) from exc
            numeric = _numeric_features(features)
            vector = [numeric.get(k, 0.0) for k in names]
            try:
                prob = predict_backend(clf, vector)
            except BackendPredictionError:
                raise
            except Exception as exc:
                raise BackendPredictionError(
                    f"{model_type} predict failed: {type(exc).__name__}: {exc}"[:500]
                ) from exc
            if not math.isfinite(prob):
                raise BackendPredictionError(f"{model_type} produced non-finite probability")
            return min(max(prob, 1e-6), 1 - 1e-6)
        raise BackendPredictionError(f"unknown model type: {model_type!r}")

    @staticmethod
    def _implied_probs_from_outcomes(
        outcomes: dict[str, tuple[float, str | None]],
    ) -> dict[str, float]:
        inv: dict[str, float] = {}
        for k, v in outcomes.items():
            try:
                odds = float(v[0])
            except Exception:
                logger.debug("trainer: invalid odds value %r", v, exc_info=True)
                continue
            if odds > 1.01 and math.isfinite(odds):
                inv[k] = 1.0 / odds
        total = sum(inv.values())
        if total <= 0:
            return {}
        return {k: v / total for k, v in inv.items()}

    def _market_probs(
        self,
        market: str,
        line: float | None,
        outcomes: dict[str, tuple[float, str | None]],
        p1_prob: float,
        model: Any,
        alpha: float = 0.0,
        market_p1: float | None = None,
        coverage_books: int = 0,
        score_distribution: Mapping[ScoreAtom, float] | None = None,
    ) -> dict[str, float]:
        implied = self._implied_probs_from_outcomes(outcomes)
        market = str(market)
        if market not in TENNIS_MARKETS:
            return {}
        if market == "match_winner":
            base = min(max(float(p1_prob), 1e-6), 1 - 1e-6)
            mp1 = float(market_p1) if market_p1 is not None else None
            usable = (
                mp1 is not None
                and int(coverage_books) >= 1
                and math.isfinite(mp1)
                and 0.0 < mp1 < 1.0
            )
            if usable and mp1 is not None:
                p1_m = min(max(mp1, 1e-6), 1 - 1e-6)
                p1 = base if model is None else apply_blend(base, p1_m, float(alpha))
                p1 = min(max(p1, 1e-6), 1 - 1e-6)
                return {"p1": p1, "p2": 1 - p1}
            return {"p1": base, "p2": 1 - base}
        if market in LINE_MARKETS:
            keys = ["over", "under"] if market in {"total_points", "total_games"} else ["p1", "p2"]
            score_probs: dict[str, float] = {}
            if score_distribution:
                score_probs = market_probabilities_for_outcomes(
                    score_distribution, canonical_tennis_market(market), line, keys
                )
            if score_probs:
                if implied and all(k in implied for k in score_probs):
                    blended = {
                        k: apply_blend(score_probs[k], implied[k], alpha) for k in score_probs
                    }
                    total = sum(blended.values())
                    return {k: v / total for k, v in blended.items()} if total > 0 else {}
                total = sum(score_probs.values())
                return {k: v / total for k, v in score_probs.items()} if total > 0 else {}
            out: dict[str, float] = {}
            if implied:
                for k in keys:
                    if k in implied:
                        out[k] = float(implied[k])
            for k in keys:
                out.setdefault(k, 0.5)
            s = sum(out.values())
            return {k: v / s for k, v in out.items()} if s > 0 else {}
        return {}  # pragma: no cover - every non-winner tennis market is a line market

    def _walk_forward_summary_from_oof_rows(
        self,
        oof_rows: list[tuple[float, int, dict[str, Any]]],
        window: int | None = None,
    ) -> dict[str, Any]:
        """Summarize walk-forward folds from already-computed OOF rows."""
        test_window = max(1, int(window or DEFAULT_TEST_WINDOW))
        predictions = len(oof_rows)
        correct = sum(1 for p, actual, _ in oof_rows if (p >= 0.5) == bool(actual))
        folds: list[dict[str, Any]] = []
        for fold_no, start in enumerate(range(0, predictions, test_window), 1):
            chunk = oof_rows[start : start + test_window]
            chunk_correct = sum(1 for p, actual, _ in chunk if (p >= 0.5) == bool(actual))
            folds.append(
                {
                    "fold": fold_no,
                    "train_size": 1 + (fold_no - 1) * test_window,
                    "test_size": len(chunk),
                    "train_end_event_uid": str(chunk[0][2].get("event_uid", "")),
                    "test_event_uids": [str(row.get("event_uid", "")) for _, _, row in chunk],
                    "accuracy": chunk_correct / len(chunk) if chunk else None,
                }
            )
        return {
            "folds": folds,
            "predictions": predictions,
            "correct": correct,
            "accuracy": (correct / predictions) if predictions else None,
            "min_train_samples": 1,
            "test_window": test_window,
        }

    def _walk_forward_oof_rows(
        self, rows: list[dict[str, Any]], window: int | None = None
    ) -> list[tuple[float, int, dict[str, Any]]]:
        """Return out-of-fold (probability, actual, source row) triples.

        Each fold fits a fresh backend model. Because folds are prefixes of the
        chronologically sorted rows, predictions for an unchanged prefix stay
        valid when new rows are appended; they are cached in the checkpoint so
        a step only fits the folds that actually contain new rows.
        """
        test_window = int(window or DEFAULT_TEST_WINDOW)

        def _row_time(r: dict[str, Any]) -> tuple[datetime, str]:
            dt = _to_dt(r.get("event_start_at")) or _to_dt(r.get("observed_at"))
            return (dt or datetime.min.replace(tzinfo=UTC), str(r.get("event_uid")))

        rows = sorted(
            (r for r in rows if r.get("actual") in (0, 1)),
            key=_row_time,
        )
        if test_window < 1 or not rows:
            return []

        uids = [str(r.get("event_uid") or "") for r in rows]
        cached_uids = self._state.get("oof_cache_uids")
        cached_probs = self._state.get("oof_cache_probs")
        cached_prob_values: list[Any] = []
        prefix = 0
        if (
            self._state.get("oof_cache_window") == test_window
            and isinstance(cached_uids, list)
            and isinstance(cached_probs, list)
        ):
            cached_prob_values = cached_probs
            for expected, cached in zip(
                uids, cached_uids, strict=False
            ):  # prefix compare stops at shorter
                if expected != str(cached):
                    break
                prefix += 1
        cache: list[float | None] = [None] * prefix
        for index in range(prefix):
            value = cached_prob_values[index] if index < len(cached_prob_values) else None
            if isinstance(value, (int, float)):
                cache[index] = float(value)

        positions = {id(row): index for index, row in enumerate(rows)}
        out: list[tuple[float, int, dict[str, Any]]] = []
        for train_rows, test_rows in walk_forward_windows(
            rows,
            test_window,
            self.embargo,
            lambda row: _row_time(row)[0],
            min_train_rows=MIN_OOF_TRAIN_ROWS,
        ):
            offset = positions[id(test_rows[0])]
            model: Any = None
            fitted = False
            fold_error_logged = False
            for step_index, row in enumerate(test_rows):
                index = offset + step_index
                cached_p = cache[index] if index < len(cache) else None
                if cached_p is not None:
                    p = cached_p
                else:
                    if not fitted:
                        model = self._fit_fold_model(train_rows)
                        fitted = True
                    try:
                        p = self._predict_with_model(model, row.get("features") or {})
                    except BackendPredictionError as exc:
                        if not fold_error_logged:
                            logger.error(
                                "OOF prediction failed for fold ending %s: %s",
                                row.get("event_uid"),
                                exc,
                            )
                            fold_error_logged = True
                        continue
                    p = min(max(float(p), 1e-6), 1.0 - 1e-6)
                    while len(cache) <= index:
                        cache.append(None)
                    cache[index] = p
                out.append((p, int(row["actual"]), row))

        self._state["oof_cache_window"] = test_window
        self._state["oof_cache_uids"] = uids[: len(cache)]
        self._state["oof_cache_probs"] = [
            cache[index] if index < len(cache) else None for index in range(len(cache))
        ]
        return out

    def _walk_forward_oof(
        self, rows: list[dict[str, Any]], window: int | None = None
    ) -> list[tuple[float, int]]:
        """Return out-of-fold (probability, actual) pairs."""
        return [(p, actual) for p, actual, _ in self._walk_forward_oof_rows(rows, window)]

    def _write_model_run(self, run: ModelRun, metrics: dict[str, Any] | None = None) -> None:
        try:
            metrics_json = json.dumps(metrics or {}, ensure_ascii=False, default=str)
        except Exception:
            logger.exception(
                "Failed to serialize metrics for model_run %s; writing empty metrics",
                run.run_id,
            )
            metrics_json = "{}"
        with self.repo.connection() as conn:
            conn.execute(
                """
                INSERT INTO model_runs(run_id, features_version, created_at, metrics_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    features_version = excluded.features_version,
                    created_at = excluded.created_at,
                    metrics_json = excluded.metrics_json
                """,
                (run.run_id, run.features_version, run.created_at, metrics_json),
            )

    def _settled_prediction_feedback(self) -> dict[str, Any]:
        """Compare stored predictions with actual results (post-settlement feedback)."""
        try:
            from betdash.analytics.forecast_quality import forecast_quality_report

            report = forecast_quality_report(self.repo)
            model = report.get("model") or {}
            market = report.get("market") or {}
            return {
                "sample_type": report.get("sample_type"),
                "warning": report.get("warning"),
                "n_settled": int(report.get("n_settled") or 0),
                "links": report.get("links") or {},
                "settlement": report.get("settlement") or {},
                "model_brier": model.get("brier"),
                "model_log_loss": model.get("log_loss"),
                "market_log_loss": market.get("log_loss_market"),
                "delta_log_loss": market.get("delta_log_loss"),
                "market_n": market.get("n"),
            }
        except Exception:
            logger.exception("settled prediction feedback failed")
            return {}

    @staticmethod
    def _cheap_oof_metrics(
        processed_rows: list[dict[str, Any]], limit: int = CHEAP_OOF_ROWS
    ) -> dict[str, Any]:
        """Cheap walk-forward OOF from already-computed Elo/Glicko probabilities.

        ``_collect_new_rows`` stores ``features["elo_p1"]`` /
        ``features["glicko_p1"]`` computed *before* each result was folded into
        the ratings, so they are genuine pre-result predictions.  Scanning only
        the most recent ``limit`` rows keeps this O(1) per step and memory-free.
        """
        from math import log

        rows = [r for r in processed_rows if r.get("actual") in (0, 1)]
        if not rows:
            return {
                "oof_samples": 0,
                "oof_elo_brier": None,
                "oof_elo_log_loss": None,
                "oof_elo_hit_rate": None,
                "oof_glicko_brier": None,
                "oof_glicko_log_loss": None,
                "oof_glicko_hit_rate": None,
            }
        window = rows[-max(1, int(limit)) :]

        def _clamp(p: float) -> float:
            try:
                p = float(p)
            except TypeError, ValueError:
                return 0.5
            if not math.isfinite(p):
                return 0.5
            return min(max(p, 1e-6), 1.0 - 1e-6)

        def _summary(prob_key: str) -> dict[str, Any]:
            brier = 0.0
            ll = 0.0
            hits = 0
            n = 0
            for r in window:
                p = _clamp((r.get("features") or {}).get(prob_key, 0.5))
                actual = float(r["actual"])
                brier += (p - actual) ** 2
                ll -= actual * log(p) + (1.0 - actual) * log(1.0 - p)
                hits += 1 if (p >= 0.5) == bool(actual) else 0
                n += 1
            return {
                "samples": n,
                "brier": round(brier / n, 6) if n else None,
                "log_loss": round(ll / n, 6) if n else None,
                "hit_rate": round(hits / n, 6) if n else None,
            }

        elo = _summary("elo_p1")
        glicko = _summary("glicko_p1")
        return {
            "oof_samples": elo["samples"],
            "oof_elo_brier": elo["brier"],
            "oof_elo_log_loss": elo["log_loss"],
            "oof_elo_hit_rate": elo["hit_rate"],
            "oof_glicko_brier": glicko["brier"],
            "oof_glicko_log_loss": glicko["log_loss"],
            "oof_glicko_hit_rate": glicko["hit_rate"],
        }

    @staticmethod
    def _feature_importance(model_next: Any) -> dict[str, Any]:
        """Top feature importances from the fitted model, if available.

        Returns an empty dict for backends without native importance (tabpfn,
        constant).  No extra fitting: reads ``.coef_`` / ``.feature_importances_``
        from the already-trained estimator, probing pipeline steps and then the
        estimator itself (a lightgbm model is stored with type "logreg" too).
        """
        if not isinstance(model_next, dict):
            return {}
        model = model_next.get("model")
        feature_names = model_next.get("features") or []
        if model is None or not feature_names:
            return {}
        estimators: list[Any] = []
        steps = getattr(model, "named_steps", None)
        if isinstance(steps, Mapping):
            estimators.extend(steps.values())
        estimators.append(model)
        importances: list[float] | None = None
        try:
            for estimator in estimators:
                coef = getattr(estimator, "coef_", None)
                if coef is not None:
                    importances = [float(abs(v)) for v in coef[0]]
                    break
                fi = getattr(estimator, "feature_importances_", None)
                if fi is not None:
                    importances = [float(v) for v in fi]
                    break
        except Exception:
            return {}
        if importances is None or len(importances) != len(feature_names):
            return {}
        ranked = sorted(
            zip(feature_names, importances, strict=True), key=lambda kv: kv[1], reverse=True
        )[:10]
        return {
            "top_features": [name for name, _ in ranked],
            "top_feature_importance": [round(imp, 6) for _, imp in ranked],
        }

    def _light_metrics(
        self,
        processed_rows: list[dict[str, Any]],
        new_rows: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Counters for the hot contour without the heavy walk-forward evaluation.

        Full evaluation (walk-forward OOF with ML backends, per-row score
        distributions) needs more memory than the hot cgroup allows and is what
        the maintenance contour exists for.  A *cheap* bounded OOF is reported
        here using the Elo/Glicko probabilities that ``_collect_new_rows``
        already computed before each result was folded into the ratings, so the
        hot contour is not blind to model quality.  Reusing the persisted blend
        state keeps the predictions identical while skipping that heavy work.
        """
        sports = sorted({str(row["sport"]) for row in processed_rows if row.get("sport")})
        cheap_oof = self._cheap_oof_metrics(processed_rows)
        return {
            "samples": len(processed_rows),
            "new_samples": len(new_rows),
            "sports": sports,
            "model_type": self._state.get("model_backend"),
            "blend_alpha": float(self._state.get("blend_alpha") or 0.0),
            "blend_pairs": None,
            "blend_alpha_source": "light_mode",
            "calibration_breakpoints": self._state.get("calibration_breakpoints"),
            "calibration_methods": {},
            "calibration_selection": {},
            "calibration_guard": None,
            "backend_selection": self._state.get("backend_selection"),
            "heavy_metrics": False,
            # Cheap bounded OOF from pre-result Elo/Glicko probabilities.
            "oof_samples": cheap_oof["oof_samples"],
            "oof_elo_brier": cheap_oof["oof_elo_brier"],
            "oof_elo_log_loss": cheap_oof["oof_elo_log_loss"],
            "oof_elo_hit_rate": cheap_oof["oof_elo_hit_rate"],
            "oof_glicko_brier": cheap_oof["oof_glicko_brier"],
            "oof_glicko_log_loss": cheap_oof["oof_glicko_log_loss"],
            "oof_glicko_hit_rate": cheap_oof["oof_glicko_hit_rate"],
            # Retained for schema parity with heavy mode (real values there).
            "oof_brier": None,
            "oof_log_loss": None,
            "oof_min_train_rows": MIN_OOF_TRAIN_ROWS,
            "calibration_ece": None,
            "holdout_days": int(getattr(self.settings, "holdout_days", 60) or 0),
            "holdout_days_effective": None,
            "holdout_span_days": None,
            "holdout_start_at": None,
            "holdout_split_mode": "none",
            "holdout": {"n": 0, "brier": None, "log_loss": None, "ece": None},
            "holdout_by_market": {},
            "holdout_calibrated": None,
        }

    def _build_metrics(
        self,
        processed_rows: list[dict[str, Any]],
        new_rows: list[dict[str, Any]],
        wf: dict[str, Any],
        oof_rows: list[tuple[float, int, dict[str, Any]]] | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        from math import log

        valid = [r for r in processed_rows if r.get("actual") in (0, 1)]

        def _row_time(r: dict[str, Any]) -> tuple[datetime, str]:
            dt = _to_dt(r.get("event_start_at")) or _to_dt(r.get("observed_at"))
            return (dt or datetime.min.replace(tzinfo=UTC), str(r.get("event_uid")))

        rows = sorted(valid, key=_row_time)
        holdout_days = max(int(getattr(self.settings, "holdout_days", 60) or 0), 0)
        holdout_split_mode = f"last_{holdout_days}_days"
        holdout_span_days = 0.0
        if len(rows) >= 2:
            first_time = _row_time(rows[0])[0]
            last_time = _row_time(rows[-1])[0]
            holdout_span_days = max(0.0, (last_time - first_time).total_seconds() / 86400.0)
        holdout_days_effective = float(holdout_days)
        holdout_start_at: str | None = None
        fit_rows, _time_holdout_rows = time_holdout(rows, days=holdout_days)
        holdout_start_dt = None
        _holdout_degenerate = len(rows) >= 5 and (
            not _time_holdout_rows
            or not fit_rows
            or len(_time_holdout_rows) < 20
            or len(fit_rows) < 20
        )
        if _holdout_degenerate:
            cut = max(1, int(len(rows) * 0.8))
            cut = min(cut, len(rows) - 1)
            fit_rows, _time_holdout_rows = rows[:cut], rows[cut:]
            holdout_split_mode = "fraction_20pct_time_ordered"
            holdout_days_effective = round(holdout_span_days * 0.2, 1)
            first = _time_holdout_rows[0]
            holdout_start_dt = _to_dt(first.get("event_start_at")) or _to_dt(
                first.get("observed_at")
            )
            raw_start = first.get("event_start_at") or first.get("observed_at")
            if raw_start is not None:
                holdout_start_at = str(raw_start)
        brier = logloss = roi = hit_rate = clv_avg = max_dd = None
        calib_bins: list[dict[str, Any]] = []
        model_type: str | None = None
        # Reconcile labels from settled linked results (settlement logic may have been corrected).
        linked_actuals = getattr(self.repo, "linked_result_actuals", None)
        if callable(linked_actuals):
            try:
                linked = linked_actuals()
                if not isinstance(linked, dict):
                    raise TypeError("expected dict from linked_result_actuals")
                for row in rows:
                    lr = linked.get(str(row.get("event_uid") or ""))
                    if isinstance(lr, dict) and lr.get("actual") in (0, 1):
                        want = int(lr["actual"])
                        if row.get("actual") != want:
                            row["actual"] = want
            except Exception:
                logger.debug("linked actual reconciliation skipped", exc_info=True)
        bad_actual = self._count_bad_actual()
        rows_with_market = sum(1 for r in valid if r.get("market_p1") is not None)
        if rows:
            # Train on the filtered rows only: otherwise bad "actual" values
            # (draws / unparsed scores) would leak into training targets.
            # In-sample diagnostic on the pre-holdout part only; skip backend
            # comparison (not needed here and would be O(n^2) via nested OOF).
            diagnostic_rows = fit_rows or rows
            model = self._fit_model(diagnostic_rows, skip_comparison=True, record_state=False)
            if isinstance(model, dict):
                model_type = str(model.get("type")) if model.get("type") is not None else None
            probs: list[float] = []
            actuals: list[int] = []
            diagnostic_error_logged = False
            for r in diagnostic_rows:
                try:
                    p = self._predict_with_model(model, r.get("features") or {})
                except BackendPredictionError as exc:
                    if not diagnostic_error_logged:
                        logger.error(
                            "diagnostic prediction failed for %s: %s",
                            r.get("event_uid"),
                            exc,
                        )
                        diagnostic_error_logged = True
                    continue
                p = min(max(float(p), 1e-6), 1 - 1e-6)
                probs.append(p)
                actuals.append(int(r["actual"]))
            if probs:
                brier = sum((p - a) ** 2 for p, a in zip(probs, actuals, strict=True)) / len(probs)
                logloss = -sum(
                    a * log(p) + (1 - a) * log(1 - p) for p, a in zip(probs, actuals, strict=True)
                ) / len(probs)
                hit_rate = sum(
                    1 for p, a in zip(probs, actuals, strict=True) if (p >= 0.5) == bool(a)
                ) / len(probs)
                for i in range(10):
                    lo, hi = i / 10, (i + 1) / 10
                    bucket = [
                        (p, a)
                        for p, a in zip(probs, actuals, strict=True)
                        if (lo <= p < hi) or (i == 9 and p == 1.0)
                    ]
                    if bucket:
                        calib_bins.append(
                            {
                                "bin_lo": lo,
                                "bin_hi": hi,
                                "count": len(bucket),
                                "avg_pred": sum(p for p, _ in bucket) / len(bucket),
                                "avg_actual": sum(a for _, a in bucket) / len(bucket),
                            }
                        )
        edge_allowed = len(rows) >= 30
        if oof_rows is None:
            oof_rows = self._walk_forward_oof_rows(rows)
        oof = [(p, actual) for p, actual, _ in oof_rows]
        perf_rows: list[dict[str, Any]] = []
        version_keys: list[tuple[Any, ...]] = []
        for p, actual, row in oof_rows:
            source = row or {}
            market = str(source.get("market") or "match_winner")
            outcome = str(source.get("outcome") or "p1")
            observed_at = source.get("observed_at")
            odds = source.get("offered_odds")
            if odds is None:
                odds = source.get("odds_decimal")
            perf_rows.append(
                {
                    "model_prob": p,
                    "market_prob": source.get("market_p1"),
                    "actual": actual,
                    "odds": odds,
                    "clv": source.get("clv"),
                    "coverage": source.get("market_coverage") or 0,
                    "event_uid": source.get("event_uid"),
                    "market": market,
                    "outcome": outcome,
                    "line": source.get("line"),
                    "observed_at": observed_at,
                    "event_start_at": source.get("event_start_at"),
                    "surface": (source.get("features") or {}).get("surface_name")
                    if isinstance(source.get("features"), Mapping)
                    else None,
                }
            )
            version_keys.append(
                (
                    str(source.get("event_uid") or ""),
                    str(observed_at or ""),
                    market,
                    outcome,
                    str(odds or ""),
                )
            )
        data_version = hashlib.sha256(repr(sorted(version_keys)).encode("utf-8")).hexdigest()[:12]
        model_backend = str(self._state.get("model_backend") or "logreg")
        run_prefix = str(run_id or self.last_run_id or "run")[:8]
        model_version = f"{FEATURES_VERSION}:{model_backend}:{run_prefix}"
        perf = oof_performance_report(perf_rows, data_version, model_version)
        blend_holdout = calibration_holdout_metrics(perf_rows)
        oof_report = calibration_report(oof)
        oof_hit_rate = sum(1 for p, a in oof if (p >= 0.5) == bool(a)) / len(oof) if oof else None
        _bins = oof_report.get("bins")
        oof_calibration_bins = list(_bins) if isinstance(_bins, list) else []
        blend_pairs = real_market_blend_pairs(oof_rows)
        blend_alpha = fit_blend_alpha(blend_pairs)
        blend_weight, blend_losses = fit_blend_weight_from_repository(self.repo)
        self._state["blend_weight"] = blend_weight
        _perf_fit, perf_holdout = time_holdout(perf_rows, days=holdout_days)
        _perf_degenerate = len(perf_rows) >= 5 and (
            not perf_holdout or not _perf_fit or len(perf_holdout) < 20 or len(_perf_fit) < 20
        )
        if _perf_degenerate:
            cut = max(1, int(len(perf_rows) * 0.8))
            cut = min(cut, len(perf_rows) - 1)
            perf_holdout = perf_rows[cut:]
        if not perf_holdout and holdout_start_dt is not None:
            perf_holdout = [
                row
                for row in perf_rows
                if (
                    _to_dt(row.get("event_start_at"))
                    or _to_dt(row.get("observed_at"))
                    or datetime.min.replace(tzinfo=UTC)
                )
                >= holdout_start_dt
            ]
        holdout_eval = evaluate_holdout(perf_holdout)
        holdout_by_market: dict[str, dict[str, Any]] = {}
        holdout_market_rows: dict[str, list[dict[str, Any]]] = {}
        for row in perf_holdout:
            market_name = str(row.get("market") or "match_winner")
            holdout_market_rows.setdefault(market_name, []).append(row)
        for market_name, market_rows in sorted(holdout_market_rows.items()):
            holdout_by_market[market_name] = evaluate_holdout(market_rows)
        holdout_ci = bootstrap_delta_ci(
            perf_holdout, n=HOLDOUT_BOOTSTRAP_RESAMPLES, seed=HOLDOUT_BOOTSTRAP_SEED
        )
        holdout_segments = segment_report(perf_holdout)
        oof_sources = [row if isinstance(row, dict) else {} for _, _, row in oof_rows]
        _oof_fit, holdout_sources = time_holdout(oof_sources, days=holdout_days)
        _oof_degenerate = len(oof_sources) >= 5 and (
            not holdout_sources or not _oof_fit or len(holdout_sources) < 20 or len(_oof_fit) < 20
        )
        if _oof_degenerate:
            _cut = max(1, int(len(oof_sources) * 0.8))
            _cut = min(_cut, len(oof_sources) - 1)
            holdout_sources = oof_sources[_cut:]
        if not holdout_sources and holdout_start_dt is not None:
            holdout_sources = [
                row
                for row in oof_sources
                if (
                    _to_dt(row.get("event_start_at"))
                    or _to_dt(row.get("observed_at"))
                    or datetime.min.replace(tzinfo=UTC)
                )
                >= holdout_start_dt
            ]
        holdout_source_ids = {id(row) for row in holdout_sources}
        calibration_pairs: dict[str, list[tuple[float, int]]] = {}
        for p, actual, row in oof_rows:
            source = row if isinstance(row, dict) else {}
            if id(source) in holdout_source_ids:
                continue
            group = market_group(str(source.get("market") or "match_winner"))
            if group:
                calibration_pairs.setdefault(group, []).append((float(p), int(actual)))
        calibration_min_samples = int(getattr(self.settings, "calibration_min_samples", 100) or 0)
        calibration_methods: dict[str, str] = {}
        calibration_selection: dict[str, dict[str, Any]] = {}
        if self._heavy_work:
            calibration_methods, calibration_selection = _select_calibration_methods(
                calibration_pairs, calibration_min_samples
            )
        calibration_breakpoints = fit_market_calibration(
            calibration_pairs,
            min_samples=calibration_min_samples,
            method_by_group=calibration_methods,
        )
        # The calibration curve above is fitted without the holdout rows, so
        # applying it to them measures the model that production actually
        # serves rather than the raw, over-confident backend output.
        calibrated_holdout_rows: list[dict[str, Any]] = []
        for row in perf_holdout:
            calibrated_prob, _group, _samples = apply_market_calibration(
                calibration_breakpoints,
                row.get("market"),
                float(row.get("model_prob") or 0.5),
            )
            calibrated_holdout_rows.append({**row, "model_prob": calibrated_prob})
        holdout_calibrated_eval = evaluate_holdout(calibrated_holdout_rows)
        holdout_calibration_delta_log_loss = (
            None
            if holdout_calibrated_eval["log_loss"] is None or holdout_eval["log_loss"] is None
            else float(holdout_calibrated_eval["log_loss"]) - float(holdout_eval["log_loss"])
        )
        # Keep the fitted isotonic curve only when it does not hurt the
        # primary metric on rows it never saw. A curve that improves ECE but
        # costs log-loss is a net loss for a probability model.
        calibration_guard = _calibration_guard(
            holdout_calibration_delta_log_loss,
            holdout_calibrated_eval["n"],
        )
        if not calibration_guard["kept"]:
            calibration_breakpoints = {}
        market_cmp = market_comparison(blend_pairs)
        stakes = []
        stake_rows = oof_rows or [(row.get("p1_prob"), None, row) for row in processed_rows]
        for p, _actual, row in stake_rows:
            coverage = int(row.get("market_coverage") or 0)
            odds = row.get("offered_odds")
            if coverage < 1 or not odds:
                continue
            try:
                odds_value = float(odds)
            except TypeError, ValueError:
                continue
            p_value = stake_probability(p, row.get("market_p1"))
            if p_value <= 0.0:
                continue
            if p_value * odds_value - 1.0 < MIN_EDGE_FOR_STAKE:
                continue
            stakes.append(kelly_fraction(p_value, odds_value))
        if len(stakes) >= 30:
            ordered_stakes = sorted(stakes)
            mid = len(ordered_stakes) // 2
            suggested_stake = (
                ordered_stakes[mid]
                if len(ordered_stakes) % 2
                else (ordered_stakes[mid - 1] + ordered_stakes[mid]) / 2
            )
        else:
            suggested_stake = 0.0
        metrics = {
            "samples": len(processed_rows),
            "new_samples": len(new_rows),
            "sports": sorted({str(r.get("sport")) for r in processed_rows}),
            "tabpfn_enabled": bool(self.settings.enable_tabpfn),
            "model_type": model_type,
            "walk_forward": wf,
            "processed_event_uids": [str(r.get("event_uid")) for r in processed_rows],
            "brier": oof_report["brier"],
            "log_loss": oof_report["log_loss"],
            "oof_brier": oof_report["brier"],
            "oof_log_loss": oof_report["log_loss"],
            "oof_samples": oof_report["n"],
            "oof_min_train_rows": MIN_OOF_TRAIN_ROWS,
            "oof_hit_rate": oof_hit_rate,
            "blend_alpha": blend_alpha,
            "blend_pairs": len(blend_pairs),
            "blend_alpha_source": "fitted" if blend_pairs else "no_market_pairs",
            "blend_weight": blend_weight,
            "blend_losses": blend_losses,
            "calibration_breakpoints": calibration_breakpoints,
            "calibration_market_groups": calibration_group_counts(calibration_breakpoints),
            "calibration_methods": calibration_methods,
            "calibration_selection": calibration_selection,
            "calibration_guard": calibration_guard,
            "calibration_min_samples": int(
                getattr(self.settings, "calibration_min_samples", 100) or 0
            ),
            "calibration_ece": oof_report.get("ece"),
            "holdout_days": holdout_days,
            "holdout_days_effective": holdout_days_effective,
            "holdout_span_days": round(holdout_span_days, 1),
            "holdout_start_at": holdout_start_at,
            "holdout_split_mode": holdout_split_mode,
            "holdout": {
                "n": holdout_eval["n"],
                "market_n": holdout_eval["market_n"],
                "accuracy": holdout_eval["accuracy"],
                "log_loss": holdout_eval["log_loss"],
                "brier": holdout_eval["brier"],
                "ece": holdout_eval["ece"],
                "market_log_loss": holdout_eval["market_log_loss"],
                "market_brier": holdout_eval["market_brier"],
                "delta_log_loss": holdout_eval["delta_log_loss"],
                "delta_brier": holdout_eval["delta_brier"],
                "bootstrap": holdout_ci,
                "segments": holdout_segments,
                "market_sanity": holdout_eval.get("market_sanity"),
            },
            "edge_verdict": {
                "market_baseline_available": holdout_eval["market_log_loss"] is not None,
                "market_baseline_sane": not bool(
                    (holdout_eval.get("market_sanity") or {}).get("suspicious")
                    or (holdout_eval.get("market_sanity") or {}).get("inversion_suspected")
                ),
                "model_beats_market_log_loss": (
                    holdout_eval["delta_log_loss"] is not None
                    and holdout_eval["delta_log_loss"] > 0
                ),
                "model_beats_market_brier": (
                    holdout_eval["delta_brier"] is not None and holdout_eval["delta_brier"] > 0
                ),
                "market_n": holdout_eval["market_n"],
                "rows_with_market_p1": rows_with_market,
                "holdout_rows_with_market_p1": holdout_eval["market_n"],
                "bootstrap_excludes_zero_log_loss": bool(
                    ((holdout_ci or {}).get("excludes_zero") or {}).get("log_loss")
                ),
                "bootstrap_excludes_zero_brier": bool(
                    ((holdout_ci or {}).get("excludes_zero") or {}).get("brier")
                ),
                "bootstrap_delta_log_loss": ((holdout_ci or {}).get("delta_log_loss") or {}),
                "market_sanity_suspicious": bool(
                    (holdout_eval.get("market_sanity") or {}).get("suspicious")
                ),
                "market_inversion_suspected": bool(
                    (holdout_eval.get("market_sanity") or {}).get("inversion_suspected")
                ),
                "diagnostic_thresholds": MIN_OOF_TRAIN_ROWS < 500
                or MIN_BACKEND_SELECTION_SAMPLES < 200,
                "min_oof_train_rows": MIN_OOF_TRAIN_ROWS,
                "min_backend_selection_samples": MIN_BACKEND_SELECTION_SAMPLES,
                "rule": "model_log_loss < market_log_loss on same holdout (delta_log_loss > 0 means model better); require bootstrap CI excludes zero and sufficient market_n before claiming edge",
            },
            "holdout_by_market": holdout_by_market,
            "holdout_calibrated": {
                "n": holdout_calibrated_eval["n"],
                "accuracy": holdout_calibrated_eval["accuracy"],
                "log_loss": holdout_calibrated_eval["log_loss"],
                "brier": holdout_calibrated_eval["brier"],
                "ece": holdout_calibrated_eval["ece"],
                "auc": holdout_calibrated_eval["auc"],
                "delta_log_loss_vs_raw": holdout_calibration_delta_log_loss,
            },
            "tabpfn_decision": {
                "enabled": bool(self.settings.enable_tabpfn),
                "reason": (
                    "enabled by configuration"
                    if self.settings.enable_tabpfn
                    else "disabled: no holdout A/B with a CI excluding 0 in its favor "
                    "(see docs/ops/model-backends.md)"
                ),
            },
            "market_comparison": market_cmp,
            "suggested_stake": suggested_stake,
            "roi": roi,
            "hit_rate": oof_hit_rate,
            "max_drawdown": max_dd,
            "clv": clv_avg,
            "calibration_bins": oof_calibration_bins,
            "oof_calibration_bins": oof_calibration_bins,
            "in_sample_brier": brier,
            "in_sample_log_loss": logloss,
            "in_sample_hit_rate": hit_rate,
            "in_sample_calibration_bins": calib_bins,
            "profit_by_market": {},
            "profit_by_league": {},
            "edge_report_allowed": edge_allowed,
            "min_edge_samples": 30,
            "bad_actual": bad_actual,
            "metrics_note": (
                "Brier/logloss/hit-rate/calibration — только out-of-fold; in_sample_* "
                "сохранены исключительно как диагностика. ROI/CLV/max drawdown требуют "
                "odds/closing на момент решения и могут быть n/a. Это симуляция, не "
                "рекомендация ставки."
            ),
        }
        metrics.update(
            {
                "oof_roi": perf["roi"],
                "oof_clv": perf["clv"],
                "oof_max_drawdown": perf["max_drawdown"],
                "oof_delta_log_loss": perf["delta_log_loss"],
                "oof_denominator": perf["denominator"],
                "oof_roi_denominator": perf["roi_denominator"],
                "oof_clv_denominator": perf["clv_denominator"],
                "holdout_log_loss": holdout_eval["log_loss"],
                "holdout_brier": holdout_eval["brier"],
                "holdout_ece": holdout_eval["ece"],
                "holdout_blend_log_loss": blend_holdout["holdout_blend_log_loss"],
                "holdout_denominator": holdout_eval["n"],
                "data_version": data_version,
                "model_version": model_version,
                "model_backend": model_backend,
                "backend_comparison": self._tag_backend_comparison(
                    self._state.get("backend_comparison"), datetime.now(UTC)
                ),
                "backend_selection": self._state.get("backend_selection"),
                "backend_comparison_by_year": dict(
                    self._state.get("backend_comparison_by_year") or {}
                ),
                "backend_tuning": dict(self._state.get("backend_tuning") or {}),
                "backend_simulation_summary": dict(
                    self._state.get("backend_simulation_summary") or {}
                ),
                "backend_simulation_config": dict(
                    self._state.get("backend_simulation_config") or {}
                ),
            }
        )
        if not edge_allowed:
            metrics["edge_warning"] = "minimum sample guard: need >= 30 resolved signals"
        return metrics

    def _count_bad_actual(self) -> int:
        try:
            events = {e.event_uid: e for e in self.repo.events_for_resolution()}
            bad = 0
            for row in self.repo.results():
                ev = events.get(str(row.get("event_uid")))
                if ev is None:
                    continue
                if self._actual_for_event(ev, row) is None:
                    bad += 1
            return bad
        except Exception:
            logger.exception("Failed to count bad_actual results")
            return 0

    def _score_distribution_rows(
        self,
        event: CanonicalEvent,
        p1_prob: float,
        run_id: str,
        observed_at: datetime,
        cached_results: Any | None = None,
    ) -> list[dict[str, Any]]:
        return build_score_distribution_rows(
            event,
            self.repo,
            p1_prob,
            run_id,
            observed_at,
            blend_weight=self._state.get("blend_weight"),
            cached_results=cached_results,
        )

    @staticmethod
    def _build_prediction_reasons(
        event: CanonicalEvent,
        features: dict[str, Any],
        p1_prob: float,
        market_p1: float | None,
        market_coverage: int,
        score_distribution: Mapping[ScoreAtom, float] | None,
        model: Any = None,
    ) -> list[str]:
        reasons: list[str] = []
        prob_pct = p1_prob * 100
        model_type = model.get("type") if isinstance(model, dict) else None
        if model is None or model_type == "elo_glicko_fallback":
            reasons.append(
                f"Базовая оценка: {prob_pct:.1f}% P1 / {100 - prob_pct:.1f}% P2 "
                "(обученная модель недоступна, fallback Elo/Glicko)."
            )
        elif model_type == "elo_sackmann_fallback":
            reasons.append(
                f"Базовая оценка: {prob_pct:.1f}% P1 / {100 - prob_pct:.1f}% P2 "
                "(по Sackmann Elo; обученная модель недоступна)."
            )
        elif model_type == "constant":
            reasons.append(
                f"Базовая оценка: {prob_pct:.1f}% P1 / {100 - prob_pct:.1f}% P2 "
                "(константная модель, недостаточно обучающих данных)."
            )
        else:
            label = str(model_type) if model_type else "model"
            reasons.append(
                f"Оценка модели ({label}): {prob_pct:.1f}% P1 / {100 - prob_pct:.1f}% P2"
            )

        def _f(key: str) -> float | None:
            val = features.get(key)
            if val is None:
                return None
            try:
                num = float(val)
            except TypeError, ValueError:
                return None
            return num if math.isfinite(num) else None

        context: list[str] = []
        elo_p1 = _f("p1_elo_sackmann")
        elo_p2 = _f("p2_elo_sackmann")
        if elo_p1 is not None and elo_p2 is not None and (elo_p1 > 0 or elo_p2 > 0):
            diff = elo_p1 - elo_p2
            fav = "P1" if diff >= 0 else "P2"
            context.append(f"Elo Sackmann {elo_p1:.0f} vs {elo_p2:.0f} ({fav} +{abs(diff):.0f})")

        surf_p1 = _f("p1_surface_elo")
        surf_p2 = _f("p2_surface_elo")
        surface = str(features.get("surface_name") or "").strip()
        if surface and surf_p1 is not None and surf_p2 is not None and (surf_p1 > 0 or surf_p2 > 0):
            diff = surf_p1 - surf_p2
            fav = "P1" if diff >= 0 else "P2"
            context.append(
                f"Surface Elo {surface} {surf_p1:.0f} vs {surf_p2:.0f} ({fav} +{abs(diff):.0f})"
            )

        rank_p1 = _f("p1_rank")
        rank_p2 = _f("p2_rank")
        if rank_p1 is not None and rank_p2 is not None and rank_p1 > 0 and rank_p2 > 0:
            fav = "P1" if rank_p1 < rank_p2 else "P2"
            context.append(f"рейтинг #{rank_p1:.0f} vs #{rank_p2:.0f} ({fav} выше)")

        form_p1 = _f("p1_form")
        form_p2 = _f("p2_form")
        if form_p1 is not None and form_p2 is not None:
            context.append(f"форма {form_p1 * 100:.0f}% vs {form_p2 * 100:.0f}%")

        h2h = _f("h2h_p1")
        if h2h is not None and h2h not in (0.5,):
            context.append(f"H2H P1 {h2h * 100:.0f}%")

        rest_p1 = _f("p1_rest_days")
        rest_p2 = _f("p2_rest_days")
        if rest_p1 is not None and rest_p2 is not None:
            context.append(f"отдых {rest_p1:.0f}д vs {rest_p2:.0f}д")

        if context:
            is_fallback = model is None or model_type in {
                "constant",
                "elo_glicko_fallback",
                "elo_sackmann_fallback",
            }
            if model_type == "elo_sackmann_fallback":
                prefix = "Контекст факторов (база — Sackmann Elo; прочие факторы — контекст): "
            elif is_fallback:
                prefix = "Контекст факторов (не драйвер модели): "
            else:
                prefix = "Контекст факторов: "
            reasons.append(prefix + "; ".join(context))

        if market_p1 is not None and market_coverage >= 1:
            m_pct = market_p1 * 100
            edge = (p1_prob - market_p1) * 100
            reasons.append(
                f"Рынок P1: {m_pct:.1f}% (покрытие {market_coverage} БК), дельта к оценке {edge:+.1f} п.п."
            )
        elif market_coverage > 0:
            reasons.append(f"Рынок: недостаточно покрытия ({market_coverage} БК)")

        if score_distribution:
            top = sorted(score_distribution.items(), key=lambda kv: -float(kv[1]))[:3]
            if top:
                parts = []
                for atom, p in top:
                    sets = "-".join(f"{a}:{b}" for a, b in atom)
                    parts.append(f"{sets} ({p * 100:.1f}%)")
                reasons.append("Топ счёта: " + ", ".join(parts))

        reasons.append("Исследовательский прогноз, не рекомендация ставки.")
        return reasons

    @staticmethod
    def _prediction_id(
        run_id: str,
        event_uid: str,
        market: str,
        line: float | None,
        outcome: str,
    ) -> str:
        """Stable id so a refresh cannot orphan bets/outcomes pointing at a row."""
        line_key = "" if line is None else f"{float(line):g}"
        key = "|".join((run_id, event_uid, market, line_key, outcome))
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]

    def _generate_predictions(
        self,
        run_id: str,
        model: Any,
        elo: dict[str, EloRating],
        glicko: dict[str, GlickoRating],
        alpha: float = 0.0,
        calibration_breaks: Sequence[tuple[float, float, float]] | None = None,
        now: datetime | None = None,
        event_uids: set[str] | None = None,
        budget_seconds: float | None = None,
    ) -> list[dict[str, Any]]:
        events = sorted(
            self.repo.events_for_resolution(),
            key=lambda event: _to_dt(event.start_at) or datetime.max.replace(tzinfo=UTC),
        )
        all_results = list(self.repo.results())
        results = {str(row["event_uid"]) for row in all_results}
        calibration = migrate_calibration_checkpoint(calibration_breaks)
        now = now or datetime.now(UTC)
        budget = (
            float(getattr(self.settings, "prediction_refresh_budget_seconds", 60.0))
            if budget_seconds is None
            else float(budget_seconds)
        )
        deadline = time.monotonic() + max(0.0, budget)
        pending: list[str] = []
        budget_exhausted = False
        preds: list[dict[str, Any]] = []
        score_rows: list[dict[str, Any]] = []
        for event in events:
            if event_uids is not None and event.event_uid not in event_uids:
                continue
            if self._stop_event.is_set():
                logger.info("trainer: stop requested; generated %d predictions so far", len(preds))
                break
            if event.event_uid in results:
                continue
            if len(event.participant_ids) < 2 or _event_has_junk_participants(event):
                continue
            start_at = _to_dt(event.start_at)
            if start_at is None:
                continue
            seconds_to_start = (start_at - now).total_seconds()
            if str(event.sport) != TENNIS_ONLY_SPORT:
                continue
            sport = TENNIS_ONLY_SPORT
            horizon_hours = 168
            if sport == "tennis":
                horizon_hours = max(
                    int(getattr(self.settings, "tennis_prediction_horizon_hours", 72)), 1
                )
            if seconds_to_start < 0:
                continue
            if seconds_to_start > horizon_hours * 3600:
                continue
            if budget_exhausted:
                pending.append(event.event_uid)
                continue
            p1, p2 = event.participant_ids[0], event.participant_ids[1]
            er = elo.setdefault(sport, EloRating())
            gr = glicko.setdefault(sport, GlickoRating())
            as_of = now
            try:
                features = build_features(event, self.repo, as_of=as_of, cached_results=all_results)
            except Exception:
                logger.exception(
                    "build_features failed for event %s; using empty features",
                    event.event_uid,
                )
                features = {}
            features["elo_p1"] = float(er.probability(p1, p2))
            features["glicko_p1"] = float(gr.probability(p1, p2))
            prediction_error: str | None = None
            try:
                p1_prob = self._predict_with_model(model, features)
            except BackendPredictionError as exc:
                prediction_error = str(exc)
                logger.error(
                    "prediction failed for event %s; switching to Elo/Glicko fallback: %s",
                    event.event_uid,
                    prediction_error,
                )
                # Disable market blend for the fallback estimate (see _market_probs).
                model = None
                p1_prob = 0.5
            reason_model = model
            if model is None:
                rt_elo = (
                    float(features.get("elo_p1", 0.5)) + float(features.get("glicko_p1", 0.5))
                ) / 2.0
                s1 = features.get("p1_elo_blend")
                s2 = features.get("p2_elo_blend")
                if s1 is None or s2 is None:
                    s1 = features.get("p1_elo_sackmann")
                    s2 = features.get("p2_elo_sackmann")
                sackmann_prob = None
                try:
                    if s1 is not None and s2 is not None:
                        s1f, s2f = float(s1), float(s2)
                        if math.isfinite(s1f) and math.isfinite(s2f):
                            sackmann_prob = 1.0 / (1.0 + 10.0 ** ((s2f - s1f) / 400.0))
                except Exception:
                    sackmann_prob = None
                error_field = {"error": prediction_error} if prediction_error else {}
                if sackmann_prob is not None and abs(rt_elo - 0.5) < 1e-9:
                    p1_prob = sackmann_prob
                    reason_model = {"type": "elo_sackmann_fallback", **error_field}
                else:
                    p1_prob = rt_elo
                    reason_model = {"type": "elo_glicko_fallback", **error_field}
            p1_prob = min(max(float(p1_prob), 1e-6), 1 - 1e-6)
            p1_prob, calibration_group, calibration_samples = apply_market_calibration(
                calibration, "match_winner", p1_prob
            )
            calibration_entry = calibration.get(calibration_group) if calibration_group else None
            calibration_applied = bool(
                isinstance(calibration_entry, Mapping) and calibration_entry.get("breakpoints")
            )
            snaps = [
                s
                for s in self.repo.last_snapshots(event.event_uid)
                if not bool(getattr(s, "is_live", False))
                and (dt := _to_dt(getattr(s, "observed_at", None))) is not None
                and dt < start_at
                and (now - dt).total_seconds() <= MARKET_PRIOR_MAX_AGE_HOURS * 3600
            ]
            decision_at = max(
                (dt for s in snaps if (dt := _to_dt(getattr(s, "observed_at", None))) is not None),
                default=None,
            )
            winner_snaps = [
                s
                for s in snaps
                if canonical_tennis_market(getattr(s, "market", "")) == "match_winner"
            ]
            market_p1, market_coverage = self._market_p1_from_snapshots(winner_snaps, start_at)
            if market_coverage < 1:
                # No market prior: shrink the probability towards 0.5 instead
                # of presenting an unanchored estimate with full confidence.
                p1_prob = 0.5 + (p1_prob - 0.5) * NO_MARKET_CONFIDENCE_FACTOR
                p1_prob = min(max(p1_prob, 1e-6), 1 - 1e-6)
            event_score_rows: list[dict[str, Any]] = []
            score_key = (
                event.event_uid,
                str(event.start_at),
                round(float(p1_prob), 12),
                run_id,
                round(float(self._state.get("blend_weight") or 0.5), 12),
                now.date().isoformat(),
            )
            cached_score_rows = self._score_cache.get(score_key)
            try:
                if cached_score_rows is not None:
                    event_score_rows = [dict(row) for row in cached_score_rows]
                else:
                    if time.monotonic() >= deadline:
                        pending.append(event.event_uid)
                        budget_exhausted = True
                        continue
                    event_score_rows = self._score_distribution_rows(
                        event, p1_prob, run_id, now, cached_results=all_results
                    )
                    if len(self._score_cache) >= MAX_SCORE_CACHE_ENTRIES:
                        self._score_cache.clear()
                    self._score_cache[score_key] = [dict(row) for row in event_score_rows]
                    score_rows.extend(event_score_rows)
            except Exception:
                logger.exception(
                    "score distribution failed for event %s; keeping legacy predictions",
                    event.event_uid,
                )
            score_distribution = next(
                (
                    row["distribution"]
                    for row in event_score_rows
                    if row.get("provider") == "blend"
                    and isinstance(row.get("distribution"), Mapping)
                    and row.get("distribution")
                ),
                None,
            )
            reasons = self._build_prediction_reasons(
                event,
                features,
                p1_prob,
                market_p1,
                market_coverage,
                score_distribution,
                model=reason_model,
            )
            if calibration_applied:
                reasons = [
                    *reasons[:-1],
                    f"Калибровка: {calibration_group} (n={calibration_samples}).",
                    reasons[-1],
                ]
            grouped: dict[tuple[str, float | None], list[tuple[Any, float | None]]] = {}
            for snap in snaps:
                market = canonical_tennis_market(snap.market)
                raw_line = getattr(snap, "line", None)
                snap_line = float(raw_line) if raw_line is not None else None
                # Adapters persist the p1-perspective line on both sides (e.g.
                # p1=-2.5 and p2=-2.5), which is also what consensus and the
                # dashboard expect. Negating p2 here split one book's pair into
                # two one-sided markets.
                grouped.setdefault((market, snap_line), []).append((snap, snap_line))
            by_market: dict[tuple[str, float | None], dict[str, tuple[float, str | None]]] = {}
            market_snaps_by_key: dict[tuple[str, float | None], list[Any]] = {}
            for (market, line), entries in grouped.items():
                slot: dict[str, tuple[float, str | None]] = {}
                for snap, _ in entries:
                    cur = slot.get(snap.outcome)
                    if cur is None or snap.odds_decimal > cur[0]:
                        slot[snap.outcome] = (snap.odds_decimal, snap.bookmaker)
                by_market[(market, line)] = slot
                market_snaps_by_key[(market, line)] = [snap for snap, _ in entries]
            urgency = 1.0 / (1.0 + max(seconds_to_start, 0) / 3600)
            tennis_bonus = 0.2 if sport == "tennis" else 0.0
            by_market.setdefault(("match_winner", None), by_market.get(("match_winner", None), {}))
            for (market, line), outcomes in by_market.items():
                if market in LINE_MARKETS and line is None:
                    continue
                raw_probs = self._market_probs(
                    market,
                    line,
                    outcomes,
                    p1_prob,
                    model,
                    alpha=0.0,
                    market_p1=market_p1,
                    coverage_books=market_coverage,
                    score_distribution=score_distribution,
                )
                market_probs = self._market_probs(
                    market,
                    line,
                    outcomes,
                    p1_prob,
                    model,
                    alpha=alpha,
                    market_p1=market_p1,
                    coverage_books=market_coverage,
                    score_distribution=score_distribution,
                )
                if not market_probs:
                    continue
                conf = max(abs(p - 0.5) * 2 for p in market_probs.values())
                priority = urgency + tennis_bonus + conf * 0.1
                market_snaps = market_snaps_by_key.get((market, line), [])
                for outcome, prob in market_probs.items():
                    odds, bk = outcomes.get(outcome, (None, None))
                    market_p, market_cov = (0.0, 0)
                    try:
                        market_p, market_cov = consensus_prob(market_snaps, outcome)
                    except Exception:
                        logger.debug(
                            "trainer: consensus_prob failed for %s/%s",
                            event.event_uid,
                            outcome,
                            exc_info=True,
                        )
                    prediction_group, prediction_samples = _calibration_exposure(
                        calibration, market
                    )
                    preds.append(
                        {
                            "prediction_id": self._prediction_id(
                                run_id, event.event_uid, market, line, outcome
                            ),
                            "model_run_id": run_id,
                            "event_uid": event.event_uid,
                            "market": market,
                            "line": line,
                            "outcome": outcome,
                            "model_prob": min(max(float(prob), 1e-6), 1 - 1e-6),
                            "raw_model_prob": raw_probs.get(outcome),
                            "market_prob": market_p if market_cov >= 1 else None,
                            "market_coverage": int(market_cov),
                            "market_observed_at": decision_at,
                            "calibration_group": prediction_group,
                            "calibration_samples": prediction_samples,
                            "odds_decimal": odds,
                            "bookmaker": bk,
                            "observed_at": decision_at,
                            "event_start_at": start_at,
                            "reasons": list(reasons),
                            "is_research_only": True,
                            "_priority_score": priority,
                            "_seconds_to_start": seconds_to_start,
                            "_sport": sport,
                        }
                    )
        if score_rows:
            try:
                self.repo.save_score_distributions(score_rows)
            except Exception:
                logger.exception("score distribution batch failed for run %s", run_id)
        preds.sort(
            key=lambda r: (
                -float(r.get("_priority_score", 0.0)),
                float(r.get("_seconds_to_start", 10**12)),
                -float(r.get("model_prob", 0.0)),
            )
        )
        max_predictions = max(int(getattr(self.settings, "max_predictions", 2000)), 100)
        # Cap both total rows and per-event rows. The previous version only
        # capped events, so multi-market events could blow past the limit.
        per_event_cap = max(4, max_predictions // 100)
        kept: list[dict[str, Any]] = []
        per_event_count: dict[str, int] = {}
        for r in preds:
            uid = str(r["event_uid"])
            if per_event_count.get(uid, 0) >= per_event_cap:
                continue
            kept.append(r)
            per_event_count[uid] = per_event_count.get(uid, 0) + 1
            if len(kept) >= max_predictions:
                break
        for r in kept:
            r.pop("_priority_score", None)
            r.pop("_seconds_to_start", None)
            r.pop("_sport", None)
        self._pending_after_generation = pending
        self._state["pending_prediction_uids"] = pending
        self._cap_pending_prediction_uids()
        return kept

    def _cap_pending_prediction_uids(self) -> None:
        pending = self._state.get("pending_prediction_uids") or []
        if not isinstance(pending, list):
            pending = []
        self._state["pending_prediction_uids"] = [str(uid) for uid in pending][
            :MAX_PENDING_PREDICTION_UIDS
        ]

    def _keep_prediction_rows(
        self,
        existing: Sequence[Mapping[str, Any]],
        *,
        changed_uids: set[str],
        pending_uids: set[str],
        resolved_uids: set[str],
        event_starts: Mapping[str, datetime | None],
        now: datetime,
    ) -> list[dict[str, Any]]:
        """Rows that stay valid: unresolved events, including already started ones."""
        keep_days = int(getattr(self.settings, "prediction_keep_days", 30))
        retention_floor = now - timedelta(days=keep_days)
        keep: list[dict[str, Any]] = []
        for row in existing:
            start = _to_dt(row.get("event_start_at"))
            if start is not None and start < retention_floor:
                # Older than the retention window: the result is not coming.
                continue
            uid = str(row.get("event_uid"))
            if uid in resolved_uids:
                continue
            if start is None or start >= now:
                current_start = event_starts.get(uid)
                if current_start is None or (
                    start is not None and abs((current_start - start).total_seconds()) > 1.0
                ):
                    # Event moved/disappeared since this prediction row was
                    # written; regenerate it instead of keeping it.
                    changed_uids.add(uid)
                if uid in changed_uids and uid not in pending_uids:
                    continue
            keep.append(dict(row))
        return keep

    @staticmethod
    def _prediction_row_key(row: Mapping[str, Any]) -> str:
        prediction_id = str(row.get("prediction_id") or "")
        if prediction_id:
            return prediction_id
        return "|".join(
            str(row.get(field) or "") for field in ("event_uid", "market", "outcome", "line")
        )

    def _merge_deferred_rows(
        self,
        existing: Sequence[Mapping[str, Any]],
        keep: Sequence[dict[str, Any]],
        preds: Sequence[dict[str, Any]],
        *,
        now: datetime,
        resolved_uids: set[str] | None = None,
        started_uids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Keep stored rows of events the budget deferred or that already started."""
        regenerated = {str(row.get("event_uid")) for row in preds}
        resolved = resolved_uids or set()
        started = started_uids or set()
        merged: dict[str, dict[str, Any]] = {}
        for row in keep:
            if str(row.get("event_uid")) in regenerated:
                continue
            merged[self._prediction_row_key(row)] = row
        deferred = set(self._pending_after_generation)
        keep_days = int(getattr(self.settings, "prediction_keep_days", 30))
        retention_floor = now - timedelta(days=keep_days)
        for row in existing:
            uid = str(row.get("event_uid"))
            if uid in regenerated or uid in resolved:
                continue
            start = _to_dt(row.get("event_start_at"))
            if start is not None and start < retention_floor:
                continue
            if (
                uid not in deferred
                and uid not in started
                and not (start is not None and start < now)
            ):
                continue
            merged.setdefault(self._prediction_row_key(row), dict(row))
        return list(merged.values()) + list(preds)

    def step(self) -> ModelRun:
        if not self._step_run_lock.acquire(blocking=False):
            logger.info("trainer: step skipped because previous run is still active")
            return self._stopped_run()
        try:
            return self._step_impl()
        finally:
            self._step_run_lock.release()

    def _step_impl(self) -> ModelRun:
        self._reload_model_artifact_if_changed()
        if self._stop_event.is_set():
            return self._stopped_run()
        snap_id, result_id = self._watermarks()

        with self._lock:
            state_snapshot = {
                "processed_rows": [dict(r) for r in (self._state.get("processed_rows") or [])],
                "processed_event_uids": [
                    str(uid) for uid in (self._state.get("processed_event_uids") or [])
                ],
                "elo": copy.deepcopy(self._elo),
                "glicko": copy.deepcopy(self._glicko),
                "last_run_id": self.last_run_id,
                "last_run_created_at": self._state.get("last_run_created_at"),
                "features_version": self._state.get("features_version"),
                "blend_alpha": self._state.get("blend_alpha", 0.0),
                "calibration_breakpoints": self._state.get("calibration_breakpoints"),
                "runs": self._state.get("runs", 0),
                "predictions_count": self._state.get("predictions_count", 0),
                "model_backend": self._state.get("model_backend"),
                "last_snapshot_id": int(self._state.get("last_snapshot_id") or 0),
                "last_result_id": int(self._state.get("last_result_id") or 0),
                "backlog": bool(self._state.get("backlog")),
            }

        processed_rows = state_snapshot["processed_rows"]
        processed_uids = {str(r.get("event_uid")) for r in processed_rows}
        processed_uids.update(state_snapshot["processed_event_uids"])
        elo_next = state_snapshot["elo"]
        glicko_next = state_snapshot["glicko"]

        max_processed_start = max(
            (dt for r in processed_rows if (dt := _to_dt(r.get("event_start_at"))) is not None),
            default=None,
        )
        watermarks_unchanged = (
            state_snapshot["last_run_id"] is not None
            and not state_snapshot["backlog"]
            and snap_id == state_snapshot["last_snapshot_id"]
            and result_id == state_snapshot["last_result_id"]
        )
        rebuild_all = False
        if not watermarks_unchanged and max_processed_start is not None:
            # If we already hold snapshot-backed market rows, do not rebuild just
            # because older non-snapshot events remain unprocessed: the collector
            # intentionally prioritizes snapshot-backed events for market proof.
            has_market_rows = any(r.get("market_p1") is not None for r in processed_rows)
            snapshot_uids_for_rebuild: set[str] | None = None
            results_by_uid = {str(r.get("event_uid")): r for r in self.repo.results()}
            for event in self.repo.events_for_resolution():
                uid = str(event.event_uid)
                if uid in processed_uids or uid not in results_by_uid:
                    continue
                actual = self._actual_for_event(event, results_by_uid[uid])
                if actual is None:
                    continue
                start_at = _to_dt(event.start_at)
                if start_at is not None and start_at < max_processed_start:
                    if has_market_rows:
                        if snapshot_uids_for_rebuild is None:
                            try:
                                with self.repo.connection(read_only=True) as conn:
                                    snapshot_uids_for_rebuild = {
                                        str(r["event_uid"])
                                        for r in conn.execute(
                                            "select distinct event_uid from odds_snapshots"
                                        ).fetchall()
                                    }
                            except Exception:
                                snapshot_uids_for_rebuild = set()
                        if uid not in snapshot_uids_for_rebuild:
                            continue
                    rebuild_all = True
                    break
        if rebuild_all:
            logger.info("trainer: late-arriving earlier result detected; rebuilding training rows")
            processed_rows = []
            processed_uids = set()
            elo_next = {}
            glicko_next = {}
            for cache_key in ("oof_cache_uids", "oof_cache_probs", "oof_cache_window"):
                self._state.pop(cache_key, None)

        if watermarks_unchanged:
            # No new snapshots or results: skip the full event/result scan and
            # let the no-op branch below only prune stale predictions.
            new_rows = []
        else:
            collect_started = time.perf_counter()
            new_rows = self._collect_new_rows(
                elo_next, glicko_next, processed_uids, limit=MAX_NEW_ROWS_PER_STEP
            )
            logger.info(
                "trainer: backlog collection took %.1fs (%d rows)",
                time.perf_counter() - collect_started,
                len(new_rows),
            )
        batch_full = len(new_rows) >= MAX_NEW_ROWS_PER_STEP
        if self._stop_event.is_set():
            return self._stopped_run()

        if not new_rows:
            model_loaded = self._model is not None
            model_next = (
                self._model
                if model_loaded
                else self._fit_model(processed_rows, skip_comparison=not self._comparison_enabled())
            )
            # Without any training rows the fallback model is deterministic, so
            # existing predictions stay valid across restarts even though the
            # fitted model object itself is not persisted.
            incremental_refresh = model_loaded or not processed_rows
            if state_snapshot["last_run_id"] is None:
                run = ModelRun(
                    run_id=str(uuid4()),
                    features_version=FEATURES_VERSION,
                    created_at=datetime.now(UTC).isoformat(timespec="microseconds"),
                )
                oof_started = time.perf_counter()
                if self._heavy_work:
                    oof_rows = self._walk_forward_oof_rows(processed_rows)
                    logger.info(
                        "trainer: initial OOF took %.1fs", time.perf_counter() - oof_started
                    )
                    metrics = self._build_metrics(
                        processed_rows,
                        [],
                        self._walk_forward_summary_from_oof_rows(oof_rows),
                        oof_rows=oof_rows,
                        run_id=run.run_id,
                    )
                else:
                    metrics = self._light_metrics(processed_rows, [])
                metrics["no_op"] = True
                self._write_model_run(run, metrics=metrics)
                preds = self._generate_predictions(
                    run.run_id,
                    model_next,
                    elo_next,
                    glicko_next,
                    alpha=float(metrics.get("blend_alpha") or 0.0),
                    calibration_breaks=metrics.get("calibration_breakpoints"),
                )
                if self._stop_event.is_set():
                    return self._stopped_run()
                self.repo.save_predictions(preds)
                feedback = self._settled_prediction_feedback()
                if feedback:
                    metrics["settled_prediction_feedback"] = feedback
                    self._write_model_run(run, metrics=metrics)
                with self._lock:
                    self._model = model_next
                    self._elo = elo_next
                    self._glicko = glicko_next
                    self._state["last_run_id"] = run.run_id
                    self._state["last_run_created_at"] = run.created_at
                    self._state["features_version"] = run.features_version
                    self._state["blend_alpha"] = float(metrics.get("blend_alpha") or 0.0)
                    self._state["calibration_breakpoints"] = metrics.get("calibration_breakpoints")
                    self._state["runs"] = int(state_snapshot["runs"]) + 1
                    self._state["predictions_count"] = len(preds)
                    self._state["last_snapshot_id"] = snap_id
                    self._state["last_result_id"] = result_id
                    self._state["backlog"] = batch_full
                    self._atomic_write_checkpoint()
                if self._model is not None:
                    self._save_model_artifact("hot")
                return run

            last_run_id = str(state_snapshot["last_run_id"])
            try:
                now = datetime.now(UTC)
                changed_uids: set[str] | None = None
                pending_before = set(self._state.get("pending_prediction_uids") or [])
                if incremental_refresh and state_snapshot["last_snapshot_id"] > 0:
                    changed_uids = self.repo.event_uids_with_snapshots_after(
                        state_snapshot["last_snapshot_id"]
                    )
                existing = self.repo.predictions_for_run(last_run_id)
                keep: list[dict[str, Any]] = []
                resolved_uids = {str(row["event_uid"]) for row in self.repo.results()}
                resolved_uids |= self.repo.linked_prediction_event_uids()
                current_starts = {
                    str(event.event_uid): _to_dt(event.start_at)
                    for event in self.repo.events_for_resolution()
                }
                started_uids = {
                    uid
                    for uid, start in current_starts.items()
                    if start is not None and start < now
                }
                if changed_uids is not None:
                    changed_uids |= pending_before
                    keep = self._keep_prediction_rows(
                        existing,
                        changed_uids=changed_uids,
                        pending_uids=pending_before,
                        resolved_uids=resolved_uids,
                        event_starts=current_starts,
                        now=now,
                    )
                    if not changed_uids and len(keep) == len(existing):
                        if (
                            snap_id != state_snapshot["last_snapshot_id"]
                            or result_id != state_snapshot["last_result_id"]
                            or state_snapshot["backlog"]
                        ):
                            # A backlog was fully drained without changing the
                            # predictions; persist that once so the next step
                            # can take the cheap path again.
                            with self._lock:
                                self._state["last_snapshot_id"] = snap_id
                                self._state["last_result_id"] = result_id
                                self._state["backlog"] = False
                                self._atomic_write_checkpoint()
                        # Nothing changed in the database and no prediction has
                        # gone stale: rewriting the run would only churn ids.
                        return ModelRun(
                            run_id=last_run_id,
                            features_version=str(state_snapshot["features_version"]),
                            created_at=str(
                                state_snapshot.get("last_run_created_at")
                                or now.isoformat(timespec="microseconds")
                            ),
                        )
                preds = self._generate_predictions(
                    last_run_id,
                    model_next,
                    elo_next,
                    glicko_next,
                    alpha=float(state_snapshot.get("blend_alpha") or 0.0),
                    calibration_breaks=state_snapshot.get("calibration_breakpoints"),
                    now=now,
                    event_uids=changed_uids,
                )
                # Rows of events deferred by the budget are preserved even
                # when they were regenerated in this pass: dropping them
                # would delete predictions that are merely late. Started
                # events keep their rows until a result resolves them.
                preds = self._merge_deferred_rows(
                    existing,
                    keep,
                    preds,
                    now=now,
                    resolved_uids=resolved_uids,
                    started_uids=started_uids,
                )
                if self._stop_event.is_set():
                    return self._stopped_run()
                # Always replace, even with an empty set, so predictions for
                # resolved events cannot survive a refresh.
                self.repo.replace_predictions(last_run_id, preds)
                with self._lock:
                    # Persist ratings picked up during prediction generation
                    # (e.g. new sports/players), otherwise they would be lost.
                    self._elo = elo_next
                    self._glicko = glicko_next
                    self._model = model_next
                    self._state["predictions_count"] = len(preds)
                    self._state["last_snapshot_id"] = snap_id
                    self._state["last_result_id"] = result_id
                    self._state["backlog"] = False
                    # pending_prediction_uids was capped and stored by
                    # _generate_predictions; _pending_after_generation keeps the
                    # uncapped list so deferred rows are never dropped.
                    self._atomic_write_checkpoint()
                if self._model is not None:
                    self._save_model_artifact("hot")
            except Exception:
                logger.exception("No-op prediction refresh failed")
            return ModelRun(
                run_id=last_run_id,
                features_version=str(state_snapshot["features_version"]),
                created_at=str(
                    state_snapshot.get("last_run_created_at")
                    or datetime.now(UTC).isoformat(timespec="microseconds")
                ),
            )

        for row in new_rows:
            observed_iso = _to_dt(row["observed_at"])
            start_iso = _to_dt(row["event_start_at"])
            market_coverage = int(row.get("market_coverage") or 0)
            market_p1 = row.get("market_p1")
            if market_coverage < 1 or not market_p1:
                market_p1 = None
            processed_rows.append(
                {
                    "event_uid": row["event_uid"],
                    "sport": row["sport"],
                    "observed_at": observed_iso.isoformat() if observed_iso else None,
                    "event_start_at": start_iso.isoformat() if start_iso else None,
                    "features": row["features"],
                    "actual": int(row["actual"]),
                    "p1": row["p1"],
                    "p2": row["p2"],
                    "market_p1": market_p1,
                    "market_coverage": market_coverage,
                    "offered_odds": row.get("offered_odds"),
                }
            )

        seen: set[str] = set()
        deduped: list[dict[str, Any]] = []
        for row in processed_rows:
            uid = str(row.get("event_uid"))
            if uid in seen:
                continue
            seen.add(uid)
            deduped.append(row)
        processed_rows = deduped

        phase_started = time.monotonic()
        if self._heavy_work:
            oof_rows = self._walk_forward_oof_rows(processed_rows)
            logger.info("trainer: walk-forward OOF took %.1fs", time.monotonic() - phase_started)
            phase_started = time.monotonic()
            if self._stop_event.is_set():
                return self._stopped_run()
            wf = self._walk_forward_summary_from_oof_rows(oof_rows)
        else:
            oof_rows = []
            wf = {}
        selected_backend = str(state_snapshot.get("model_backend") or "") or None
        should_compare = self._comparison_enabled()
        model_next = self._fit_model(
            processed_rows,
            skip_comparison=not should_compare,
            preferred_backend=selected_backend,
        )
        logger.info("trainer: model fit took %.1fs", time.monotonic() - phase_started)
        phase_started = time.monotonic()
        if self._stop_event.is_set():
            return self._stopped_run()
        run = ModelRun(
            run_id=str(uuid4()),
            features_version=FEATURES_VERSION,
            created_at=datetime.now(UTC).isoformat(timespec="microseconds"),
        )
        metrics = (
            self._build_metrics(processed_rows, new_rows, wf, oof_rows=oof_rows, run_id=run.run_id)
            if self._heavy_work
            else self._light_metrics(processed_rows, new_rows)
        )
        if not self._heavy_work and model_next is not None:
            metrics.update(self._feature_importance(model_next))
        self._write_model_run(run, metrics=metrics)
        # Predictions live in one long-lived run: the model run above is only
        # the metrics record. Reusing the id keeps the prediction table small
        # and lets deferred events keep their stored rows.
        previous_run_id = str(state_snapshot.get("last_run_id") or "")
        prediction_run_id = previous_run_id or run.run_id
        existing = self.repo.predictions_for_run(prediction_run_id) if previous_run_id else []
        preds = self._generate_predictions(
            prediction_run_id,
            model_next,
            elo_next,
            glicko_next,
            alpha=float(metrics.get("blend_alpha") or 0.0),
            calibration_breaks=metrics.get("calibration_breakpoints"),
        )
        logger.info("trainer: prediction generation took %.1fs", time.monotonic() - phase_started)
        if self._stop_event.is_set():
            return self._stopped_run()
        merge_now = datetime.now(UTC)
        preds = self._merge_deferred_rows(
            existing,
            [],
            preds,
            now=merge_now,
            resolved_uids={str(row["event_uid"]) for row in self.repo.results()}
            | self.repo.linked_prediction_event_uids(),
            started_uids={
                str(event.event_uid)
                for event in self.repo.events_for_resolution()
                if (event_started_at := _to_dt(event.start_at)) is not None
                and event_started_at < merge_now
            },
        )
        self.repo.replace_predictions(prediction_run_id, preds)
        feedback = self._settled_prediction_feedback()
        if feedback:
            metrics["settled_prediction_feedback"] = feedback
            self._write_model_run(run, metrics=metrics)

        with self._lock:
            self._elo = elo_next
            self._glicko = glicko_next
            self._model = model_next
            self._state["last_run_id"] = prediction_run_id
            if previous_run_id:
                self._state["last_run_created_at"] = (
                    state_snapshot.get("last_run_created_at") or run.created_at
                )
            else:
                self._state["last_run_created_at"] = run.created_at
            self._state["features_version"] = run.features_version
            self._state["blend_alpha"] = float(metrics.get("blend_alpha") or 0.0)
            self._state["calibration_breakpoints"] = metrics.get("calibration_breakpoints")
            self._state["last_snapshot_id"] = snap_id
            self._state["last_result_id"] = result_id
            self._state["backlog"] = batch_full
            self._state["runs"] = int(state_snapshot["runs"]) + 1
            known_uids = set(processed_uids)
            known_uids.update(str(r.get("event_uid")) for r in processed_rows)
            self._state["processed_event_uids"] = sorted(known_uids)
            self._state["processed_rows"] = processed_rows
            self._state["processed_count"] = len(processed_rows)
            self._state["predictions_count"] = len(preds)
            self._atomic_write_checkpoint()

        if self._model is not None:
            self._save_model_artifact("hot")
        return run

    def start(self) -> None:
        if self._scheduler is not None:
            return
        self._stop_event.clear()
        scheduler = BackgroundScheduler()
        interval = max(int(getattr(self.settings, "poll_seconds", 90)), 1)
        scheduler.add_job(
            self.step,
            "interval",
            seconds=interval,
            max_instances=1,
            misfire_grace_time=60,
            coalesce=True,
            replace_existing=True,
            id="trainer-step",
        )
        scheduler.start()
        self._scheduler = scheduler

    def stop(self) -> None:
        """Ask a running step to stop and shut the scheduler down without waiting."""
        self._stop_event.set()
        scheduler = self._scheduler
        self._scheduler = None
        if scheduler is not None:
            scheduler.shutdown(wait=False)
