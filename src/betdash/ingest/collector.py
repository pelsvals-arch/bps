"""Resilient polling collector for bookmaker adapters."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Callable
from urllib import request as urlrequest
from uuid import uuid4

from apscheduler.schedulers.background import BackgroundScheduler

from betdash.config import Settings
from betdash.db.repository import AdapterHealth, Repository, Snapshot
from betdash.ingest.backoff import reconnect_delay
from betdash.normalize import (
    MVP_SPORTS,
    EntityRegistry,
    canon_market,
    canon_sport,
    canonical_outcome,
    normalize_event,
)
from betdash.normalize.models import RawOdd

logger = logging.getLogger(__name__)

_sleep = time.sleep

_ALERT_WEBHOOK_TIMEOUT_SECONDS = 5.0


def alerts_path(settings: Settings) -> Path:
    """JSONL alert log kept next to the database file."""
    return Path(settings.db_path).parent / "alerts.jsonl"


def _post_alert_webhook(url: str, payload: dict[str, Any]) -> None:
    data = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    request = urlrequest.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlrequest.urlopen(request, timeout=_ALERT_WEBHOOK_TIMEOUT_SECONDS) as response:  # noqa: S310
        response.read()


def emit_alert(settings: Settings, kind: str, message: str, **fields: Any) -> None:
    """Record an operational alert as a JSON line and, best effort, POST it.

    Alerts are telemetry: any failure here is logged and swallowed so the
    collector and worker keep running.
    """

    payload: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "kind": kind,
        "message": message,
        **fields,
    }
    path = alerts_path(settings)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
    except Exception:
        logger.exception("collector: failed to append alert to %s", path)
    url = getattr(settings, "alert_webhook_url", None)
    if not url:
        return
    try:
        _post_alert_webhook(str(url), payload)
    except Exception:
        logger.warning("collector: alert webhook POST failed", exc_info=True)


class Collector:
    """Poll adapters, normalize quotes, and persist immutable snapshots."""

    def __init__(
        self,
        settings: Settings,
        repository: Repository,
        adapters: list[Any],
        registry: EntityRegistry,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.adapters = adapters
        self.registry = registry
        self._scheduler: BackgroundScheduler | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._lock = Lock()
        self._adapter_locks: dict[int, Lock] = {}
        self._adapter_locks_guard = Lock()
        self._error_counts: dict[str, int] = {}
        self._degraded_streaks: dict[str, int] = {}
        self._degraded_alerted: set[str] = set()
        self._last_success: dict[str, datetime | None] = {}
        self._adapter_versions: dict[str, str] = {}
        self._rows_parsed: dict[str, int] = {}
        self._rows_dropped: dict[str, int] = {}
        self._parse_errors: dict[str, int] = {}
        self._seed_health_from_repository()

    def poll_once(self, run_id: str | None = None) -> int:
        """Poll all adapters once. Never raises to caller."""
        try:
            fetch_results = self._fetch_all_adapters()
        except Exception:
            logger.exception("collector: adapter fetch orchestration failed")
            fetch_results = []
        with self._lock:
            return self._poll_once_locked(run_id or uuid4().hex, fetch_results)

    def _seed_health_from_repository(self) -> None:
        try:
            rows = (
                self.repository.list_adapter_health()
                if hasattr(self.repository, "list_adapter_health")
                else self.repository.adapter_health()
            )
        except Exception:
            logger.debug("Failed to seed adapter health from repository", exc_info=True)
            return
        if not rows:
            return
        for row in rows:
            self._error_counts[row.bookmaker] = row.error_count
            self._last_success[row.bookmaker] = row.last_success
            self._adapter_versions[row.bookmaker] = row.adapter_version
            self._rows_parsed[row.bookmaker] = int(getattr(row, "rows_parsed", 0) or 0)
            self._rows_dropped[row.bookmaker] = int(getattr(row, "rows_dropped", 0) or 0)
            self._parse_errors[row.bookmaker] = int(getattr(row, "parse_errors", 0) or 0)

    def _ensure_bookmaker_state(self, adapter: Any, bookmaker: str) -> None:
        if bookmaker in self._error_counts:
            return
        try:
            rows = (
                self.repository.list_adapter_health()
                if hasattr(self.repository, "list_adapter_health")
                else self.repository.adapter_health()
            )
        except Exception:
            logger.debug(
                "collector: failed to read adapter health for %s", bookmaker, exc_info=True
            )
            rows = []
        for row in rows or []:
            if row.bookmaker != bookmaker:
                continue
            self._error_counts[bookmaker] = row.error_count
            self._last_success[bookmaker] = row.last_success
            self._adapter_versions[bookmaker] = row.adapter_version
            self._rows_parsed[bookmaker] = int(getattr(row, "rows_parsed", 0) or 0)
            self._rows_dropped[bookmaker] = int(getattr(row, "rows_dropped", 0) or 0)
            self._parse_errors[bookmaker] = int(getattr(row, "parse_errors", 0) or 0)
            return
        self._error_counts.setdefault(bookmaker, 0)
        self._last_success.setdefault(bookmaker, None)
        self._rows_parsed.setdefault(bookmaker, 0)
        self._rows_dropped.setdefault(bookmaker, 0)
        self._parse_errors.setdefault(bookmaker, 0)
        try:
            self._adapter_versions.setdefault(bookmaker, self._adapter_version(adapter))
        except Exception:
            logger.debug(
                "collector: failed to get adapter version for %s", bookmaker, exc_info=True
            )
            self._adapter_versions.setdefault(bookmaker, "unknown")

    def _db_write_with_retry(self, fn: Callable[..., int], *args: Any, **kwargs: Any) -> int:
        """Retry transient SQLite 'database is locked' errors with exponential backoff."""
        last_exc: Exception | None = None
        for attempt in range(4):
            try:
                return fn(*args, **kwargs)
            except sqlite3.OperationalError as exc:
                if "database is locked" not in str(exc):
                    raise
                last_exc = exc
                delay = 0.5 * (2**attempt)
                logger.warning(
                    "collector: DB write locked (attempt %d/4), retrying in %.1fs: %s",
                    attempt + 1,
                    delay,
                    exc,
                )
                time.sleep(delay)
        assert last_exc is not None
        raise last_exc

    def _poll_once_locked(
        self,
        run_id: str | None = None,
        fetch_results: list[tuple[Any, str, list[RawOdd] | None, str | None]] | None = None,
    ) -> int:
        for adapter in self.adapters:
            self._ensure_bookmaker_state(adapter, self._bookmaker(adapter))

        snapshots: list[Snapshot] = []
        events: dict[str, Any] = {}
        ready: list[tuple[Any, str, int, str, set[str], dict[str, int | bool]]] = []

        for adapter, bookmaker, raw_odds, fetch_error in fetch_results or []:
            if fetch_error is not None:
                logger.warning("Adapter %s fetch failed: %s", bookmaker, fetch_error)
                self._mark_degraded(
                    adapter,
                    bookmaker,
                    last_error=fetch_error,
                    rows_last_poll=0,
                    rows_parsed=0,
                    rows_dropped=0,
                    parse_errors=0,
                )
                continue

            if not raw_odds:
                logger.info("Adapter %s returned empty snapshot", bookmaker)
                # No frames is a no-data condition, not a transport/parse failure.
                # Keep health visible but avoid inflating error_count across polls.
                # The loop head already continued on a real fetch error.
                self._mark_degraded(
                    adapter,
                    bookmaker,
                    last_error="empty_snapshot",
                    rows_last_poll=0,
                    rows_parsed=0,
                    rows_dropped=0,
                    parse_errors=0,
                    increment_errors=False,
                )
                continue

            try:
                payload_hash = self._payload_hash(raw_odds)
            except Exception:
                logger.exception("Adapter %s payload hash failed", bookmaker)
                self._mark_degraded(
                    adapter,
                    bookmaker,
                    last_error="payload_hash_error",
                    rows_last_poll=len(raw_odds),
                    rows_parsed=0,
                    rows_dropped=len(raw_odds),
                    parse_errors=1,
                )
                continue
            try:
                normalized, canonicals, stats = self._normalize_fetched(adapter, raw_odds, run_id)
            except Exception as exc:
                logger.exception("Adapter %s normalization failed", bookmaker)
                self._mark_degraded(
                    adapter,
                    bookmaker,
                    last_error=f"ingest:{type(exc).__name__}",
                    rows_last_poll=len(raw_odds),
                    payload_hash=payload_hash,
                    rows_parsed=0,
                    rows_dropped=len(raw_odds),
                    parse_errors=1,
                )
                continue

            had_persistable = bool(stats.get("persistable"))
            if not had_persistable:
                self._mark_degraded(
                    adapter,
                    bookmaker,
                    last_error="no_persistable_rows",
                    rows_last_poll=len(raw_odds),
                    payload_hash=payload_hash,
                    rows_parsed=int(stats.get("parsed", 0)),
                    rows_dropped=int(stats.get("dropped", 0)),
                    parse_errors=int(stats.get("parse_errors", 0)),
                )
                continue

            snapshots.extend(normalized)
            events.update(canonicals)
            contributed = {str(snapshot.event_uid) for snapshot in normalized}
            ready.append((adapter, bookmaker, len(raw_odds), payload_hash, contributed, stats))

        if not snapshots:
            return 0
        try:
            saved = self._db_write_with_retry(
                self.repository.save_ingest_batch,
                list(events.values()),
                self._dedupe_snapshots(snapshots),
                collapse_repeats=True,
            )
        except Exception as exc:
            logger.exception("collector: failed to persist ingest batch")
            for adapter, bookmaker, rows, payload_hash, _, stats in ready:
                self._mark_degraded(
                    adapter,
                    bookmaker,
                    last_error=f"persist:{type(exc).__name__}",
                    rows_last_poll=rows,
                    payload_hash=payload_hash,
                    rows_parsed=int(stats.get("parsed", 0)),
                    rows_dropped=int(stats.get("dropped", 0)),
                    parse_errors=int(stats.get("parse_errors", 0)),
                )
            return 0

        for adapter, bookmaker, rows, payload_hash, _contributed, stats in ready:
            self._mark_ok(
                adapter,
                bookmaker,
                rows_last_poll=rows,
                payload_hash=payload_hash,
                rows_parsed=int(stats.get("parsed", 0)),
                rows_dropped=int(stats.get("dropped", 0)),
                parse_errors=int(stats.get("parse_errors", 0)),
            )
        try:
            close_markets = getattr(self.repository, "close_markets_for_started_events", None)
            if callable(close_markets):
                close_markets(datetime.now(timezone.utc))
        except Exception:
            logger.debug("collector: failed to close markets for started events", exc_info=True)
        return saved

    def _adapter_lock(self, adapter: Any) -> Lock:
        """Return the per-adapter fetch lock shared across polls."""
        key = id(adapter)
        with self._adapter_locks_guard:
            lock = self._adapter_locks.get(key)
            if lock is None:
                lock = Lock()
                self._adapter_locks[key] = lock
            return lock

    def _fetch_with_retry(self, adapter: Any) -> tuple[Any, str, list[RawOdd] | None, str | None]:
        """Fetch one adapter, retrying transient failures without double backoff."""
        bookmaker = self._bookmaker(adapter)
        lock = self._adapter_lock(adapter)
        if not lock.acquire(blocking=False):
            # An abandoned fetch from an earlier poll is still running; two
            # threads mutating the same adapter state would corrupt it.
            logger.warning("collector: fetch already running for %s; skipping", bookmaker)
            return adapter, bookmaker, None, "fetch_in_progress"
        try:
            handles_own_retry = bool(getattr(adapter, "handles_own_retry", False))
            attempts = 1 if handles_own_retry else 3
            rows: list[RawOdd] | None = None
            error: str | None = None
            for attempt in range(1, attempts + 1):
                try:
                    rows = list(adapter.fetch_snapshot() or [])
                    error = None
                except Exception as exc:
                    rows = None
                    error = f"{type(exc).__name__}: {exc}"
                    logger.warning(
                        "collector: adapter fetch failed for %s (attempt %d/%d)",
                        bookmaker,
                        attempt,
                        attempts,
                        exc_info=True,
                    )
                if rows or attempt == attempts:
                    break
                error_count = self._error_counts.get(bookmaker, 0) or attempt
                _sleep(min(5.0, reconnect_delay(error_count)))
            return adapter, bookmaker, rows, error
        finally:
            lock.release()

    def _fetch_all_adapters(
        self, timeout: float = 120.0
    ) -> list[tuple[Any, str, list[RawOdd] | None, str | None]]:
        """Fetch all adapters concurrently, preserving submission order.

        Reuses a single ThreadPoolExecutor across polls instead of creating
        and tearing one down on every call.
        """
        if not self.adapters:
            return []

        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=min(4, len(self.adapters)))
        pool = self._executor

        future_map: dict[Any, Any] = {}
        results: list[tuple[Any, str, list[RawOdd] | None, str | None]] = []
        for adapter in self.adapters:
            bookmaker = self._bookmaker(adapter)
            lock = self._adapter_lock(adapter)
            if lock.locked():
                results.append((adapter, bookmaker, None, "fetch_in_progress"))
                continue
            future_map[pool.submit(self._fetch_with_retry, adapter)] = adapter
        done, not_done = wait(future_map.keys(), timeout=timeout)
        for future, adapter in future_map.items():
            bookmaker = self._bookmaker(adapter)
            if future in done:
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append((adapter, bookmaker, None, f"{type(exc).__name__}: {exc}"))
            else:
                results.append((adapter, bookmaker, None, "fetch_timeout"))
        return results

    def _normalize_fetched(
        self, adapter: Any, raw_odds: list[RawOdd], run_id: str | None = None
    ) -> tuple[list[Snapshot], dict[str, Any], dict[str, int | bool]]:
        snapshots: list[Snapshot] = []
        events: dict[str, Any] = {}
        stats: dict[str, int | bool] = {
            "parsed": 0,
            "dropped": 0,
            "parse_errors": 0,
            "persistable": False,
        }
        for raw in raw_odds:
            try:
                if raw.is_live:
                    stats["dropped"] = int(stats["dropped"]) + 1
                    continue
                sport = canon_sport(raw.sport)
                market = canon_market(raw.market, raw.bookmaker)
                if sport not in MVP_SPORTS:
                    stats["dropped"] = int(stats["dropped"]) + 1
                    continue
                if (
                    market.startswith("unknown_")
                    and len(tuple(getattr(raw, "participants", ()) or ())) < 2
                ):
                    # Stat/prop noise often has no two-sided event identity.
                    stats["dropped"] = int(stats["dropped"]) + 1
                    continue
                canonical = normalize_event(raw, self.registry)
                if canonical.mapping_confidence < 0.5:
                    stats["dropped"] = int(stats["dropped"]) + 1
                    continue
                snapshot = Snapshot(
                    event_uid=canonical.event_uid,
                    bookmaker=raw.bookmaker,
                    market=market,
                    outcome=canonical_outcome(raw, canonical),
                    line=getattr(raw, "line", None),
                    odds_decimal=raw.odds_decimal,
                    observed_at=raw.observed_at,
                    source_event_id=raw.source_event_id,
                    adapter_version=self._adapter_version(adapter),
                    is_live=raw.is_live,
                    source_url=getattr(raw, "source_url", None),
                    payload_hash=self._payload_hash([raw]),
                    market_version=self._adapter_version(adapter),
                    run_id=run_id,
                )
                snapshots.append(snapshot)
                events[canonical.event_uid] = canonical
                stats["parsed"] = int(stats["parsed"]) + 1
                stats["persistable"] = True
            except Exception:
                stats["parse_errors"] = int(stats["parse_errors"]) + 1
                logger.debug(
                    "collector: snapshot normalization skipped row for %s",
                    getattr(raw, "bookmaker", "?"),
                    exc_info=True,
                )
                continue
        return snapshots, events, stats

    @staticmethod
    def _payload_hash(raw_odds: list[RawOdd]) -> str:
        """Deterministic hash for adapter payload identity/debugging.

        Uses first 500 rows, sorted canonically. Hash is a debug/identity signal;
        it is not a dedupe key for snapshots (see _dedupe_snapshots).
        """
        rows = [
            {
                "source_event_id": str(getattr(r, "source_event_id", "") or ""),
                "market": str(getattr(r, "market", "") or ""),
                "outcome": str(getattr(r, "outcome", "") or ""),
                "line": (
                    None if (line_value := getattr(r, "line", None)) is None else float(line_value)
                ),
                "odds_decimal": float(getattr(r, "odds_decimal", None) or 0.0),
            }
            for r in raw_odds[:500]
        ]
        rows.sort(
            key=lambda r: (
                r["source_event_id"],
                r["market"],
                r["outcome"],
                "" if r["line"] is None else f"{float(r['line']):.12g}",
                f"{float(r['odds_decimal']):.12g}",
            )
        )
        payload = json.dumps(
            rows,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _dedupe_snapshots(snapshots: list[Snapshot]) -> list[Snapshot]:
        def key(snapshot: Snapshot) -> tuple[str, str, str, str, float, datetime, str]:
            return (
                str(snapshot.event_uid),
                str(snapshot.bookmaker),
                str(snapshot.market),
                str(snapshot.outcome),
                float(snapshot.line) if snapshot.line is not None else -1e308,
                snapshot.observed_at,
                str(snapshot.adapter_version),
            )

        seen: set[tuple[str, str, str, str, float, datetime, str]] = set()
        result: list[Snapshot] = []
        for snapshot in sorted(snapshots, key=key):
            identity = key(snapshot)
            if identity in seen:
                continue
            seen.add(identity)
            result.append(snapshot)
        return result

    def start(self) -> None:
        """Register periodic polling using Settings.poll_seconds."""
        with self._lock:
            if self._scheduler is not None:
                return
            scheduler = BackgroundScheduler()
            scheduler.add_job(
                self.poll_once,
                "interval",
                seconds=self.settings.poll_seconds,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=max(60, int(self.settings.poll_seconds)),
                replace_existing=True,
                id="collector-poll",
            )
            scheduler.start()
            self._scheduler = scheduler

    def stop(self) -> None:
        """Shut scheduler down cleanly."""
        with self._lock:
            scheduler = self._scheduler
            self._scheduler = None
            executor = self._executor
            self._executor = None
        if scheduler is not None:
            scheduler.shutdown(wait=False)
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)

    def health(self) -> list[AdapterHealth]:
        """Return current adapter health known to collector/repository."""
        if hasattr(self.repository, "list_adapter_health"):
            result = self.repository.list_adapter_health()
            return list(result) if result is not None else []
        result = self.repository.adapter_health()
        if isinstance(result, list):
            return result
        return []

    def _mark_ok(
        self,
        adapter: Any,
        bookmaker: str,
        *,
        rows_last_poll: int | None = None,
        payload_hash: str | None = None,
        rows_parsed: int | None = None,
        rows_dropped: int | None = None,
        parse_errors: int | None = None,
    ) -> None:
        now = datetime.now(timezone.utc)
        self._error_counts[bookmaker] = 0
        self._degraded_streaks[bookmaker] = 0
        self._degraded_alerted.discard(bookmaker)
        self._last_success[bookmaker] = now
        version = self._adapter_version(adapter)
        self._adapter_versions[bookmaker] = version
        freshness = 0.0
        self._upsert_health(
            bookmaker,
            "ok",
            now,
            0,
            version,
            last_error=None,
            rows_last_poll=rows_last_poll,
            payload_hash=payload_hash,
            freshness_sec=freshness,
            rows_parsed=rows_parsed,
            rows_dropped=rows_dropped,
            parse_errors=parse_errors,
        )

    def _mark_degraded(
        self,
        adapter: Any,
        bookmaker: str,
        *,
        last_error: str | None = None,
        rows_last_poll: int | None = None,
        payload_hash: str | None = None,
        rows_parsed: int | None = None,
        rows_dropped: int | None = None,
        parse_errors: int | None = None,
        increment_errors: bool = True,
    ) -> None:
        if increment_errors:
            self._error_counts[bookmaker] = self._error_counts.get(bookmaker, 0) + 1
        else:
            self._error_counts.setdefault(bookmaker, 0)
        version = self._adapter_version(adapter)
        self._adapter_versions[bookmaker] = version
        last_success = self._last_success.get(bookmaker)
        try:
            adapter_health = adapter.health()
            if last_success is None:
                last_success = adapter_health.last_success
        except Exception:
            logger.debug(
                "collector: failed to read adapter.health() for %s", bookmaker, exc_info=True
            )
        self._last_success[bookmaker] = last_success
        freshness = None
        if last_success is not None:
            ts = last_success
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            freshness = max(0.0, (datetime.now(timezone.utc) - ts).total_seconds())
        self._upsert_health(
            bookmaker,
            "degraded",
            last_success,
            self._error_counts[bookmaker],
            version,
            last_error=last_error,
            rows_last_poll=rows_last_poll,
            payload_hash=payload_hash,
            freshness_sec=freshness,
            rows_parsed=rows_parsed,
            rows_dropped=rows_dropped,
            parse_errors=parse_errors,
        )
        streak = self._degraded_streaks.get(bookmaker, 0) + 1
        self._degraded_streaks[bookmaker] = streak
        threshold = max(1, int(getattr(self.settings, "alert_degraded_polls", 5)))
        if streak >= threshold and bookmaker not in self._degraded_alerted:
            self._degraded_alerted.add(bookmaker)
            message = f"adapter {bookmaker} degraded for {streak} consecutive polls"
            logger.warning("collector: %s (last error: %s)", message, last_error)
            emit_alert(
                self.settings,
                "adapter_degraded",
                message,
                bookmaker=bookmaker,
                consecutive=streak,
                last_error=last_error,
            )

    def _upsert_health(
        self,
        bookmaker: str,
        status: str,
        last_success: datetime | None,
        error_count: int,
        adapter_version: str,
        *,
        last_error: str | None = None,
        rows_last_poll: int | None = None,
        payload_hash: str | None = None,
        freshness_sec: float | None = None,
        rows_parsed: int | None = None,
        rows_dropped: int | None = None,
        parse_errors: int | None = None,
    ) -> None:
        if rows_parsed is not None:
            self._rows_parsed[bookmaker] = int(rows_parsed)
        if rows_dropped is not None:
            self._rows_dropped[bookmaker] = int(rows_dropped)
        if parse_errors is not None:
            self._parse_errors[bookmaker] = int(parse_errors)
        health = AdapterHealth(
            bookmaker=bookmaker,
            status=status,
            last_success=last_success,
            error_count=error_count,
            adapter_version=adapter_version,
            last_error=last_error,
            rows_last_poll=rows_last_poll,
            payload_hash=payload_hash,
            freshness_sec=freshness_sec,
            rows_parsed=self._rows_parsed.get(bookmaker),
            rows_dropped=self._rows_dropped.get(bookmaker),
            parse_errors=self._parse_errors.get(bookmaker),
        )
        # Support brief interface and existing repository.
        try:
            upsert = getattr(self.repository, "adapter_health_upsert", None)
            if callable(upsert):
                upsert(health)
                return
            upsert = getattr(self.repository, "upsert_adapter_health", None)
            if callable(upsert):
                upsert(health)
                return
            # brief-named method form
            if callable(getattr(self.repository, "adapter_health", None)):
                try:
                    # Try brief signature: adapter_health(bookmaker, status, last_success, error_count, adapter_version)
                    self.repository.adapter_health(
                        bookmaker, status, last_success, error_count, adapter_version
                    )  # type: ignore[misc]
                    return
                except TypeError:
                    pass
            self.repository.upsert_adapter_health(health)
        except Exception:
            # Health telemetry must never take the poll loop down.
            logger.exception("collector: failed to persist adapter health for %s", bookmaker)

    def _bookmaker(self, adapter: Any) -> str:
        try:
            health = adapter.health()
            if health.bookmaker:
                return health.bookmaker
        except Exception:
            logger.debug("collector: failed to get bookmaker name from adapter", exc_info=True)
        return str(getattr(adapter, "bookmaker", "unknown"))

    def _adapter_version(self, adapter: Any) -> str:
        try:
            version = adapter.health().adapter_version
            if version:
                return version
        except Exception:
            logger.debug("collector: failed to get adapter version", exc_info=True)
        return str(getattr(adapter, "adapter_version", "unknown"))
