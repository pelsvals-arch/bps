"""Link predictions to results by canonical participant pair and date."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from betdash.normalize.alias_generator import DEFAULT_ALIAS_PATH
from betdash.normalize.registry import normalize_name

_PREFIXES = ("name:", "unresolved:", "ambiguous:", "resolved:")
# Linking resolves thousands of fuzzy player names; hold computed links in
# memory and commit them in short chunks so the collector never contends with
# a multi-minute SQLite write transaction.
_LINK_COMMIT_CHUNK = 500
_ALIAS_REVERSE: dict[str, str] | None = None


def clear_alias_cache() -> None:
    """Drop cached reverse aliases after the alias file changes."""
    global _ALIAS_REVERSE
    _ALIAS_REVERSE = None


def _alias_reverse() -> dict[str, str]:
    global _ALIAS_REVERSE
    if _ALIAS_REVERSE is None:
        mapping: dict[str, str] = {}
        try:
            raw = json.loads(Path(DEFAULT_ALIAS_PATH).read_text(encoding="utf-8"))
        except OSError, ValueError:
            raw = {}
        for canonical, aliases in raw.items():
            if not isinstance(aliases, list):
                continue
            for alias in aliases:
                mapping[normalize_name(alias)] = normalize_name(canonical)
        _ALIAS_REVERSE = mapping
    return _ALIAS_REVERSE


def _canonical_key(value: Any) -> str:
    text = str(value or "")
    for prefix in _PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix) :]
            break
    normalized = normalize_name(text)
    return _alias_reverse().get(normalized, normalized)


def _resolver_for(repo: Any) -> Any:
    """Build a combined cross-script name resolver from local result sources."""
    path = getattr(repo, "path", None)
    if not path:
        return None
    try:
        from betdash.normalize.name_resolver import SackmannNameResolver

        names: dict[str, str] = {}
        with repo.connection(read_only=True) as conn:
            # Result names are the settlement truth and must be preferred over
            # bookmaker/Cyrillic canonical names. Fuzzy resolution to them
            # prevents a cyrillic exact-match winner from shadowing Latin names.
            queries = (
                "SELECT participant_a FROM results UNION ALL SELECT participant_b FROM results",
                "SELECT winner_name FROM sackmann_matches UNION ALL SELECT loser_name FROM sackmann_matches",
                "SELECT value FROM canonical_events, json_each(canonical_events.participant_ids)",
            )
            for query in queries:
                try:
                    for row in conn.execute(query).fetchall():
                        if row[0]:
                            names.setdefault(normalize_name(str(row[0])), str(row[0]))
                except Exception:
                    continue
                if names:
                    break
        if not names:
            return None
        return SackmannNameResolver(list(names.values()))
    except Exception:  # pragma: no cover - missing corpus is a normal state
        return None


def _resolved_key(value: Any, resolver: Any, cache: dict[str, str]) -> str:
    key = _canonical_key(value)
    if resolver is None or not key:
        return key
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        resolved = resolver.resolve(key)
    except Exception:
        resolved = None
    target = normalize_name(resolved.canonical_name) if resolved is not None else key
    cache[key] = target
    return target


def _day(value: Any) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    try:
        return datetime.strptime(text[:10], "%d/%m/%Y").date()
    except ValueError:
        return None


def link_prediction_results(repo: Any) -> dict[str, int]:
    """Create links for prediction events whose result uses another UID."""
    report = {"linked": 0, "skipped": 0}
    with repo.connection() as conn:
        prediction_rows = conn.execute(
            """
            SELECT DISTINCT p.event_uid, c.participant_ids, c.start_at
            FROM predictions p
            JOIN canonical_events c ON c.event_uid = p.event_uid
            LEFT JOIN results r ON r.event_uid = p.event_uid
            WHERE r.event_uid IS NULL
            """
        ).fetchall()
        now = datetime.now(UTC)
        target_days: set[date] = set()
        for row in prediction_rows:
            start = _day(row["start_at"])
            if start is None or start > now.date():
                continue
            target_days.update(start + timedelta(days=offset) for offset in (-1, 0, 1))
        # Only results whose date falls inside the candidate window can match;
        # event_date is stored ISO so a lexicographic range is date-correct.
        # Legacy non-ISO rows are still loaded so old formats keep matching.
        if target_days:
            result_rows = conn.execute(
                """
                SELECT event_uid, participant_a, participant_b, event_date FROM results
                WHERE (event_date >= ? AND event_date <= ?)
                   OR event_date NOT GLOB '????-??-??*'
                """,
                (min(target_days).isoformat(), max(target_days).isoformat()),
            ).fetchall()
        else:
            result_rows = []
        resolver = _resolver_for(repo)
        cache: dict[str, str] = {}
        by_key: dict[tuple[tuple[str, str], date], list[str]] = {}
        for row in result_rows:
            day = _day(row["event_date"])
            if day is None or day not in target_days:
                continue
            pair = (
                _resolved_key(row["participant_a"], resolver, cache),
                _resolved_key(row["participant_b"], resolver, cache),
            )
            pair = (min(pair), max(pair))
            by_key.setdefault((pair, day), []).append(str(row["event_uid"]))
        pending_links: list[tuple[str, str, float]] = []
        for row in prediction_rows:
            try:
                participants = json.loads(row["participant_ids"])
            except TypeError, ValueError:
                participants = []
            day = _day(row["start_at"])
            if not isinstance(participants, list) or len(participants) != 2 or day is None:
                report["skipped"] += 1
                continue
            if day > now.date():
                # A match that has not started cannot have a result yet.
                report["skipped"] += 1
                continue
            pair = (
                _resolved_key(participants[0], resolver, cache),
                _resolved_key(participants[1], resolver, cache),
            )
            pair = (min(pair), max(pair))
            # A match may finish after midnight in another timezone, so the
            # result date can sit one day away from the scheduled start.
            candidates = [
                uid
                for offset in (-1, 0, 1)
                for uid in by_key.get((pair, day + timedelta(days=offset)), [])
            ]
            if not candidates:
                report["skipped"] += 1
                continue
            # Берём первого кандидата (список отсортирован по дате в by_key).
            candidate = candidates[0]
            pending_links.append((row["event_uid"], candidate, 1.0))
            report["linked"] += 1
        for start in range(0, len(pending_links), _LINK_COMMIT_CHUNK):
            conn.executemany(
                """
                INSERT OR REPLACE INTO prediction_result_links
                    (prediction_event_uid, result_event_uid, confidence)
                VALUES (?,?,?)
                """,
                pending_links[start : start + _LINK_COMMIT_CHUNK],
            )
            conn.commit()
    return report
