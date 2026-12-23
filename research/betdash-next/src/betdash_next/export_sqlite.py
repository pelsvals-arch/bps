"""Read-only export of unambiguous settled tennis results from BetDash SQLite."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from .types import normalise_tour

_NON_MATCH_RE = re.compile(
    r"\bret(?:ired|irement)?\b|walk\s?over|\bw/o\b|\bdef\b|default|"
    r"abandoned|cancelled|postponed|suspended|unfinished|not played",
    re.IGNORECASE,
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalise_name(value: str) -> str:
    text = unicodedata.normalize("NFKD", str(value)).casefold()
    return "".join(character for character in text if character.isalnum())


def _tour_and_best_of(*league_labels: str) -> tuple[str, int]:
    """Resolve tour from all available labels without silently choosing conflicts."""
    labels = [str(label or "").strip() for label in league_labels if str(label or "").strip()]
    recognised = {normalise_tour(label) for label in labels}
    recognised.discard("OTHER")
    if len(recognised) == 1:
        tour = next(iter(recognised))
    elif len(recognised) > 1:
        # Conflicting explicit source labels are not safe to guess.
        tour = "OTHER"
    else:
        upper = " | ".join(labels).upper()
        # Some feeds append the tour after the tournament name, e.g. "Doha · WTA".
        found = set()
        if re.search(r"\bCHALLENGER\b", upper):
            found.add("CHALLENGER")
        if re.search(r"\bATP\b", upper):
            found.add("ATP")
        if re.search(r"\bWTA\b", upper):
            found.add("WTA")
        if re.search(r"\bITF\b", upper):
            found.add("ITF")
        tour = next(iter(found)) if len(found) == 1 else "OTHER"

    text = " | ".join(labels).casefold()
    grand_slams = (
        "australian open",
        "roland garros",
        "french open",
        "wimbledon",
        "us open",
    )
    best_of = 5 if tour == "ATP" and any(name in text for name in grand_slams) else 3
    return tour, best_of



def _prepare_export_row(
    row: sqlite3.Row, participants: dict[str, str]
) -> tuple[dict[str, object] | None, str | None]:
    """Convert one source row into an identity-safe canonical outcome."""
    try:
        participant_ids = json.loads(row["participant_ids"])
    except (TypeError, ValueError):
        return None, "invalid_participant_ids_json"
    if not isinstance(participant_ids, list) or len(participant_ids) != 2:
        return None, "participant_count_not_two"

    candidates: dict[str, str] = {}
    for participant_id in participant_ids:
        pid = str(participant_id)
        display_name = participants.get(pid)
        if display_name:
            candidates[pid] = _normalise_name(display_name)
        elif pid.startswith("name:"):
            candidates[pid] = _normalise_name(pid[5:])
    if len(candidates) != 2 or len(set(candidates.values())) != 2:
        return None, "participant_identity_unresolved"

    winner_name = _normalise_name(row["participant_a"])
    loser_name = _normalise_name(row["participant_b"])
    winner_ids = [pid for pid, name in candidates.items() if name == winner_name]
    loser_ids = [pid for pid, name in candidates.items() if name == loser_name]
    if len(winner_ids) != 1 or len(loser_ids) != 1 or winner_ids[0] == loser_ids[0]:
        return None, "result_names_do_not_match_canonical_ids"

    raw_date = str(row["event_date"])
    try:
        match_day = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
    except ValueError:
        try:
            match_day = datetime.strptime(raw_date, "%d/%m/%Y")
        except ValueError:
            return None, "invalid_event_date"
    if match_day.tzinfo is not None:
        match_day = match_day.astimezone(UTC)
    day = match_day.date().isoformat()

    result_league = str(row["result_league"] or "").strip()
    canonical_league = str(row["canonical_league"] or "").strip()
    tour, best_of = _tour_and_best_of(result_league, canonical_league)
    player_1_id, player_2_id = sorted(candidates)
    source = str(row["source"] or "unknown")
    score_fingerprint = re.sub(r"\s+", "", str(row["score"] or "").casefold())

    return {
        "match_id": str(row["event_uid"]),
        "match_start_at": day,
        "time_precision": "date",
        "tour": tour,
        "surface": "unknown",
        "best_of": best_of,
        "player_1_id": player_1_id,
        "player_2_id": player_2_id,
        "winner_id": winner_ids[0],
        "tournament_id": "",
        "source": source,
        "sources": source,
        "source_count": 1,
        "result_league": result_league,
        "canonical_league": canonical_league,
        "_score_fingerprint": score_fingerprint,
    }, None


def _duplicate_signature(record: dict[str, object]) -> tuple[str, ...]:
    return (
        str(record["match_start_at"]),
        str(record["tour"]),
        str(record["best_of"]),
        str(record["player_1_id"]),
        str(record["player_2_id"]),
        str(record["winner_id"]),
        str(record["_score_fingerprint"]),
    )


def _merge_provenance(records: list[dict[str, object]]) -> dict[str, object]:
    """Merge provenance only after every record has the same safe outcome key."""
    merged = records[0].copy()
    sources = sorted({str(record["source"]) for record in records})
    merged["source"] = sources[0] if len(sources) == 1 else "multiple"
    merged["sources"] = "|".join(sources)
    merged["source_count"] = len(sources)
    for field in ("result_league", "canonical_league"):
        labels = sorted({str(record[field]) for record in records if record[field]})
        merged[field] = " | ".join(labels)
    merged.pop("_score_fingerprint", None)
    return merged


def _can_reconcile_duplicates(records: list[dict[str, object]]) -> bool:
    """Require a recognized tour, a non-empty score, and identical match outcomes."""
    if not records:
        return False
    if any(record["tour"] == "OTHER" or not record["_score_fingerprint"] for record in records):
        return False
    return len({_duplicate_signature(record) for record in records}) == 1


def export_sqlite(
    db_path: str | Path,
    output_csv: str | Path,
    manifest_path: str | Path | None = None,
    source_filter: str | None = None,
) -> dict:
    database = Path(db_path).expanduser().resolve()
    output = Path(output_csv).expanduser().resolve()
    manifest_file = (
        Path(manifest_path).expanduser().resolve()
        if manifest_path
        else output.with_suffix(".manifest.json")
    )
    if not database.is_file():
        raise FileNotFoundError(f"SQLite database not found: {database}")
    if output == database or manifest_file == database:
        raise ValueError("export output paths must not overwrite the source SQLite database")
    if manifest_file == output:
        raise ValueError("CSV output and manifest paths must be different")
    database_hash = _sha256_file(database)
    uri = f"file:{quote(database.as_posix(), safe='/')}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    try:
        # Keep result rows and participant identities on one SQLite snapshot.
        connection.execute("BEGIN")
        query = """
            SELECT r.event_uid, r.participant_a, r.participant_b, r.score,
                   r.comment, r.league AS result_league, r.event_date, r.source,
                   c.league AS canonical_league, c.participant_ids
            FROM results AS r
            JOIN canonical_events AS c ON c.event_uid = r.event_uid
            WHERE r.event_date IS NOT NULL
              AND r.participant_a IS NOT NULL
              AND r.participant_b IS NOT NULL
        """
        parameters: tuple[str, ...] = ()
        if source_filter:
            query += " AND COALESCE(r.source, '') LIKE ?"
            parameters = (f"%{source_filter}%",)
        query += " ORDER BY r.event_date, r.event_uid, COALESCE(r.source, '')"
        rows = connection.execute(query, parameters).fetchall()
        participants = {
            str(row["participant_id"]): str(row["display_name"])
            for row in connection.execute(
                "SELECT participant_id, display_name FROM participants WHERE sport = 'tennis'"
            )
        }
    finally:
        connection.close()
    if _sha256_file(database) != database_hash:
        raise RuntimeError("source SQLite snapshot changed during export")

    output.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "match_id",
        "match_start_at",
        "time_precision",
        "tour",
        "surface",
        "best_of",
        "player_1_id",
        "player_2_id",
        "winner_id",
        "tournament_id",
        "source",
        "sources",
        "source_count",
        "result_league",
        "canonical_league",
    ]
    accepted = []
    skipped = Counter()
    duplicate_reconciliation = Counter()
    invalid_duplicate_reasons: Counter[str] = Counter()
    source_counts = Counter(str(row["source"] or "unknown") for row in rows)
    exported_source_counts: Counter[str] = Counter()
    league_label_counts: Counter[str] = Counter()
    league_label_counts_by_source: dict[str, Counter[str]] = {}
    grouped_rows: dict[str, list[tuple[dict[str, object] | None, str | None]]] = {}

    for row in rows:
        # Count source labels before any row-level exclusion so the manifest
        # describes the raw joined source population, not only exportable rows.
        source = str(row["source"] or "unknown")
        result_league = str(row["result_league"] or "").strip()
        canonical_league = str(row["canonical_league"] or "").strip()
        league = result_league or canonical_league
        league_label = league or "<empty>"
        league_label_counts[league_label] += 1
        league_label_counts_by_source.setdefault(source, Counter())[league_label] += 1

        match_id = str(row["event_uid"] or "")
        if not match_id:
            skipped["missing_event_uid"] += 1
            continue
        comment_and_score = f"{row['comment'] or ''} {row['score'] or ''}"
        if _NON_MATCH_RE.search(comment_and_score):
            prepared, error = None, "retirement_walkover_or_non_played_match"
        else:
            prepared, error = _prepare_export_row(row, participants)
        grouped_rows.setdefault(match_id, []).append((prepared, error))

    for match_id, entries in sorted(grouped_rows.items()):
        if len(entries) == 1:
            record, error = entries[0]
            if record is None:
                skipped[error or "invalid_row"] += 1
                continue
            record.pop("_score_fingerprint", None)
            accepted.append(record)
            exported_source_counts[str(record["source"])] += 1
            continue

        records = [record for record, _ in entries if record is not None]
        errors = [error for record, error in entries if record is None]
        duplicate_reconciliation["duplicate_groups"] += 1
        if errors:
            # One bad copy makes the full group unsafe: do not cherry-pick the
            # valid-looking row while an identity/result conflict is unresolved.
            skipped["duplicate_event_uid_invalid_group"] += len(entries)
            duplicate_reconciliation["invalid_groups"] += 1
            duplicate_reconciliation["quarantined_rows"] += len(entries)
            invalid_duplicate_reasons.update(error for error in errors if error)
            continue

        if _can_reconcile_duplicates(records):
            merged = _merge_provenance(records)
            accepted.append(merged)
            for source in str(merged["sources"]).split("|"):
                exported_source_counts[source] += 1
            extra_rows = len(entries) - 1
            skipped["duplicate_event_uid_reconciled_extra_rows"] += extra_rows
            duplicate_reconciliation["reconciled_groups"] += 1
            duplicate_reconciliation["reconciled_extra_rows"] += extra_rows
        else:
            skipped["duplicate_event_uid_conflicting"] += len(entries)
            duplicate_reconciliation["conflicting_groups"] += 1
            duplicate_reconciliation["quarantined_rows"] += len(entries)

    accepted.sort(key=lambda item: (item["match_start_at"], item["match_id"]))
    with output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(accepted)

    tour_counts = Counter(item["tour"] for item in accepted)
    target_counts = Counter(
        "player_1_wins" if item["winner_id"] == item["player_1_id"] else "player_2_wins"
        for item in accepted
    )
    manifest = {
        "schema_version": "1.2",
        "created_at_utc": datetime.now(UTC).isoformat(),
        "source_database": database.name,
        "source_database_sha256": database_hash,
        "source_filter": source_filter or "all sources",
        "source_counts": dict(source_counts),
        "exported_source_counts": dict(exported_source_counts),
        "league_label_counts": dict(league_label_counts),
        "league_label_counts_by_source": {
            source: dict(counts) for source, counts in sorted(league_label_counts_by_source.items())
        },
        "output_csv": output.name,
        "output_csv_sha256": _sha256_file(output),
        "rows_exported": len(accepted),
        "rows_skipped": dict(skipped),
        "duplicate_reconciliation": {
            **dict(duplicate_reconciliation),
            "invalid_row_reasons": dict(invalid_duplicate_reasons),
            "policy": "same_event_day_tour_best_of_players_winner_and_nonempty_score_v1",
        },
        "tour_counts": dict(tour_counts),
        "target_counts": {
            "player_1_wins": target_counts["player_1_wins"],
            "player_2_wins": target_counts["player_2_wins"],
        },
        "timestamp_precision": "date_only",
        "surface": "unknown (not present in the selected results schema)",
        "market_odds_included": False,
        "limitations": [
            "The source result date has day precision, not an exact match start time.",
            "All same-day matches are treated as one batch; results update ratings from the following UTC date.",
            "Surface is unknown because the selected results/canonical event schema does not guarantee it.",
            "Best-of is inferred from league text; ATP Grand Slam labels are treated as best-of-five, "
            "all others as best-of-three.",
            "Rows with ambiguous participant identities or retirement/walkover/non-played markers are excluded.",
            "This export does not prove complete coverage of ATP/WTA/Challenger/ITF.",
            "Raw source and canonical league labels are retained for classification diagnostics.",
            "Duplicate event IDs are merged only when every row is valid and the day, recognized tour, "
            "best-of, participants, winner, and non-empty normalized score match; all other duplicate "
            "groups are quarantined.",
            "tournament_id is blank because event_uid is a match identifier, not a verified tournament identifier.",
        ],
    }
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="Path to a separate SQLite snapshot (read-only)")
    parser.add_argument("--output", required=True, help="Output canonical CSV path")
    parser.add_argument("--manifest", help="Output JSON manifest path")
    parser.add_argument("--source", help="Optional result source substring filter; default exports all sources")
    args = parser.parse_args(argv)
    manifest = export_sqlite(args.db, args.output, args.manifest, args.source)
    print(json.dumps(manifest, indent=2, ensure_ascii=False))
    return 0
