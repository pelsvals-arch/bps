from __future__ import annotations

from betdash.db.repository import Repository


def replay_report(
    repository: Repository, event_uid: str | None = None
) -> dict[str, int | list[int]]:
    """Read-only consistency report; the repository must already be initialized."""
    sql = "SELECT id, payload_hash, correction_type, supersedes FROM odds_snapshots"
    params: tuple[object, ...] = ()
    if event_uid is not None:
        sql += " WHERE event_uid = ?"
        params = (event_uid,)
    sql += " ORDER BY id"

    with repository.connection(ensure_schema=False, read_only=True) as connection:
        rows = connection.execute(sql, params).fetchall()

    ids = {int(row["id"]) for row in rows}
    id_to_payload = {int(row["id"]): row["payload_hash"] for row in rows}
    corrections = [row for row in rows if row["supersedes"] is not None]
    unmatched = [
        int(row["id"])
        for row in corrections
        if int(row["supersedes"]) not in ids
    ]
    conflicts = [
        int(row["id"])
        for row in corrections
        if row["correction_type"] is None
        and int(row["supersedes"]) in id_to_payload
        and row["payload_hash"] is not None
        and id_to_payload[int(row["supersedes"])] is not None
        and row["payload_hash"] != id_to_payload[int(row["supersedes"])]
    ]

    return {
        "rows": len(rows),
        "corrections": len(corrections),
        "unmatched_supersedes": unmatched,
        "payload_hash_conflicts": conflicts,
    }
