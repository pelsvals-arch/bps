from __future__ import annotations

from datetime import datetime, timedelta, timezone

from _sqlite import sqlite_connection
from betdash.db.repository import Repository, Snapshot

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def history(db_path, event_uid="e1"):
    with sqlite_connection(db_path) as conn:
        return conn.execute(
            "SELECT odds_decimal, observed_at FROM odds_snapshots WHERE event_uid = ? ORDER BY id",
            (event_uid,),
        ).fetchall()


def snap(observed_at: datetime, odds: float = 2.0, **overrides) -> Snapshot:
    values = {
        "event_uid": "e1",
        "bookmaker": "pari",
        "market": "match_winner",
        "outcome": "p1",
        "odds_decimal": odds,
        "observed_at": observed_at,
        "source_event_id": "src",
        "adapter_version": "1",
        "is_live": False,
    }
    values.update(overrides)
    return Snapshot(**values)


def test_collapse_repeats_moves_observed_at_instead_of_inserting(tmp_path):
    repo = Repository(str(tmp_path / "bet.sqlite"))
    later = NOW + timedelta(seconds=90)

    assert repo.save_snapshots([snap(NOW)], collapse_repeats=True) == 1
    assert repo.save_snapshots([snap(later)], collapse_repeats=True) == 0

    [stored] = repo.last_snapshots("e1")
    assert stored.odds_decimal == 2.0
    assert stored.observed_at == later


def test_collapse_repeats_inserts_when_the_price_changes(tmp_path):
    repo = Repository(str(tmp_path / "bet.sqlite"))
    later = NOW + timedelta(seconds=90)

    repo.save_snapshots([snap(NOW, odds=2.0)], collapse_repeats=True)
    assert repo.save_snapshots([snap(later, odds=2.2)], collapse_repeats=True) == 1

    rows = history(tmp_path / "bet.sqlite")
    assert [row[0] for row in rows] == [2.0, 2.2]


def test_collapse_repeats_never_touches_live_rows(tmp_path):
    repo = Repository(str(tmp_path / "bet.sqlite"))
    later = NOW + timedelta(seconds=90)

    repo.save_snapshots([snap(NOW, is_live=True)], collapse_repeats=True)
    assert repo.save_snapshots([snap(later, is_live=True)], collapse_repeats=True) == 1

    assert len(history(tmp_path / "bet.sqlite")) == 2


def test_collapse_repeats_never_touches_corrections(tmp_path):
    repo = Repository(str(tmp_path / "bet.sqlite"))
    later = NOW + timedelta(seconds=90)

    repo.save_snapshots([snap(NOW)], collapse_repeats=True)
    correction = snap(later, correction_type="provider", supersedes=1)
    assert repo.save_snapshots([correction], collapse_repeats=True) == 1


def test_collapse_repeats_dedupes_within_one_batch(tmp_path):
    repo = Repository(str(tmp_path / "bet.sqlite"))

    saved = repo.save_snapshots(
        [snap(NOW), snap(NOW + timedelta(seconds=30)), snap(NOW + timedelta(seconds=60))],
        collapse_repeats=True,
    )

    assert saved == 1
    [stored] = repo.last_snapshots("e1")
    assert stored.observed_at == NOW + timedelta(seconds=60)


def test_collapse_repeats_keeps_series_separate_per_book(tmp_path):
    repo = Repository(str(tmp_path / "bet.sqlite"))
    later = NOW + timedelta(seconds=90)

    repo.save_snapshots([snap(NOW, bookmaker="pari")], collapse_repeats=True)
    assert repo.save_snapshots([snap(later, bookmaker="winline")], collapse_repeats=True) == 1


def test_save_ingest_batch_can_collapse_repeats(tmp_path):
    repo = Repository(str(tmp_path / "bet.sqlite"))
    later = NOW + timedelta(seconds=90)

    assert repo.save_ingest_batch([], [snap(NOW)], collapse_repeats=True) == 1
    assert repo.save_ingest_batch([], [snap(later)], collapse_repeats=True) == 0

    [stored] = repo.last_snapshots("e1")
    assert stored.observed_at == later


def test_collapse_repeats_is_opt_in(tmp_path):
    repo = Repository(str(tmp_path / "bet.sqlite"))
    later = NOW + timedelta(seconds=90)

    repo.save_snapshots([snap(NOW)])
    assert repo.save_snapshots([snap(later)]) == 1

    assert len(history(tmp_path / "bet.sqlite")) == 2
