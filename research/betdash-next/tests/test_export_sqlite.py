from __future__ import annotations

import csv
import sqlite3

import pytest

from betdash_next.export_sqlite import _NON_MATCH_RE, _normalise_name, export_sqlite
from betdash_next.types import load_csv


def test_exporter_is_read_only_and_maps_result_names_to_canonical_ids(tmp_path) -> None:
    database = tmp_path / "snapshot.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE results (
            event_uid TEXT, participant_a TEXT, participant_b TEXT, score TEXT,
            comment TEXT, league TEXT, event_date TEXT, source TEXT
        );
        CREATE TABLE canonical_events (
            event_uid TEXT, league TEXT, participant_ids TEXT
        );
        CREATE TABLE participants (
            participant_id TEXT, display_name TEXT, sport TEXT
        );
        """
    )
    connection.execute(
        "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("event-1", "Alice A.", "Bob B.", "6-3 6-4", "", "ATP Tour", "2024-01-02", "tennis-data"),
    )
    connection.execute(
        "INSERT INTO canonical_events VALUES (?, ?, ?)",
        ("event-1", "ATP Tour", '["player-a", "player-b"]'),
    )
    connection.executemany(
        "INSERT INTO participants VALUES (?, ?, ?)",
        [
            ("player-a", "Alice A", "tennis"),
            ("player-b", "Bob B", "tennis"),
        ],
    )
    connection.commit()
    connection.close()

    before = database.read_bytes()
    output = tmp_path / "matches.csv"
    manifest = export_sqlite(database, output)
    after = database.read_bytes()

    assert before == after
    assert manifest["rows_exported"] == 1
    assert manifest["target_counts"] == {"player_1_wins": 1, "player_2_wins": 0}
    assert manifest["timestamp_precision"] == "date_only"
    with output.open(encoding="utf-8", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["match_start_at"] == "2024-01-02"
    assert row["time_precision"] == "date"
    assert row["player_1_id"] == "player-a"
    assert row["winner_id"] == "player-a"
    assert row["surface"] == "unknown"
    assert row["tournament_id"] == ""


def test_exporter_excludes_retirements_and_unmapped_names(tmp_path) -> None:
    database = tmp_path / "snapshot.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE results (
            event_uid TEXT, participant_a TEXT, participant_b TEXT, score TEXT,
            comment TEXT, league TEXT, event_date TEXT, source TEXT
        );
        CREATE TABLE canonical_events (
            event_uid TEXT, league TEXT, participant_ids TEXT
        );
        CREATE TABLE participants (
            participant_id TEXT, display_name TEXT, sport TEXT
        );
        """
    )
    connection.execute(
        "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("event-1", "Alice", "Bob", "4-2 RET", "Retired", "WTA", "2024-01-02", "tennis-data"),
    )
    connection.execute(
        "INSERT INTO canonical_events VALUES (?, ?, ?)",
        ("event-1", "WTA", '["player-a", "player-b"]'),
    )
    connection.executemany(
        "INSERT INTO participants VALUES (?, ?, ?)",
        [("player-a", "Alice", "tennis"), ("player-b", "Bob", "tennis")],
    )
    connection.commit()
    connection.close()

    manifest = export_sqlite(database, tmp_path / "matches.csv")
    assert manifest["rows_exported"] == 0
    assert manifest["rows_skipped"]["retirement_walkover_or_non_played_match"] == 1

def test_exporter_includes_espn_source_by_default(tmp_path) -> None:
    database = tmp_path / "snapshot.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE results (
            event_uid TEXT, participant_a TEXT, participant_b TEXT, score TEXT,
            comment TEXT, league TEXT, event_date TEXT, source TEXT
        );
        CREATE TABLE canonical_events (
            event_uid TEXT, league TEXT, participant_ids TEXT
        );
        CREATE TABLE participants (
            participant_id TEXT, display_name TEXT, sport TEXT
        );
        """
    )
    connection.execute(
        "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("espn:match-1", "Alice A.", "Bob B.", "6-3 6-4", "", "WTA · Doha", "2024-01-02", "espn"),
    )
    connection.execute(
        "INSERT INTO canonical_events VALUES (?, ?, ?)",
        ("espn:match-1", "WTA · Doha", '["player-a", "player-b"]'),
    )
    connection.executemany(
        "INSERT INTO participants VALUES (?, ?, ?)",
        [
            ("player-a", "Alice A", "tennis"),
            ("player-b", "Bob B", "tennis"),
        ],
    )
    connection.commit()
    connection.close()

    output = tmp_path / "matches.csv"
    manifest = export_sqlite(database, output)

    assert manifest["rows_exported"] == 1
    assert manifest["source_filter"] == "all sources"
    assert manifest["source_counts"] == {"espn": 1}
    assert manifest["exported_source_counts"] == {"espn": 1}
    assert manifest["tour_counts"] == {"WTA": 1}
    assert manifest["league_label_counts"] == {"WTA · Doha": 1}
    with output.open(encoding="utf-8", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["source"] == "espn"
    assert row["result_league"] == "WTA · Doha"
    assert row["canonical_league"] == "WTA · Doha"
    assert row["tournament_id"] == ""

def test_exporter_normalizes_offset_aware_dates_to_utc_day(tmp_path) -> None:
    database = tmp_path / "snapshot.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE results (
            event_uid TEXT, participant_a TEXT, participant_b TEXT, score TEXT,
            comment TEXT, league TEXT, event_date TEXT, source TEXT
        );
        CREATE TABLE canonical_events (
            event_uid TEXT, league TEXT, participant_ids TEXT
        );
        CREATE TABLE participants (
            participant_id TEXT, display_name TEXT, sport TEXT
        );
        """
    )
    connection.execute(
        "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "event-utc",
            "Alice A.",
            "Bob B.",
            "6-3 6-4",
            "",
            "ATP Tour",
            "2024-01-02T00:30:00+02:00",
            "espn",
        ),
    )
    connection.execute(
        "INSERT INTO canonical_events VALUES (?, ?, ?)",
        ("event-utc", "ATP Tour", '["player-a", "player-b"]'),
    )
    connection.executemany(
        "INSERT INTO participants VALUES (?, ?, ?)",
        [
            ("player-a", "Alice A", "tennis"),
            ("player-b", "Bob B", "tennis"),
        ],
    )
    connection.commit()
    connection.close()

    output = tmp_path / "matches.csv"
    manifest = export_sqlite(database, output)

    assert manifest["rows_exported"] == 1
    with output.open(encoding="utf-8", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["match_start_at"] == "2024-01-01"

def test_exporter_player_orientation_is_independent_of_winner(tmp_path) -> None:
    database = tmp_path / "snapshot.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE results (
            event_uid TEXT, participant_a TEXT, participant_b TEXT, score TEXT,
            comment TEXT, league TEXT, event_date TEXT, source TEXT
        );
        CREATE TABLE canonical_events (
            event_uid TEXT, league TEXT, participant_ids TEXT
        );
        CREATE TABLE participants (
            participant_id TEXT, display_name TEXT, sport TEXT
        );
        """
    )
    connection.execute(
        "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("event-2", "Bob B.", "Alice A.", "6-3 6-4", "", "ATP Tour", "2024-01-03", "espn"),
    )
    connection.execute(
        "INSERT INTO canonical_events VALUES (?, ?, ?)",
        ("event-2", "ATP Tour", '["player-b", "player-a"]'),
    )
    connection.executemany(
        "INSERT INTO participants VALUES (?, ?, ?)",
        [
            ("player-a", "Alice A", "tennis"),
            ("player-b", "Bob B", "tennis"),
        ],
    )
    connection.commit()
    connection.close()

    output = tmp_path / "matches.csv"
    manifest = export_sqlite(database, output)
    matches = load_csv(output)

    assert manifest["rows_exported"] == 1
    assert len(matches) == 1
    assert matches[0].p1 == "player-a"
    assert matches[0].p2 == "player-b"
    assert matches[0].winner == "player-b"
    assert matches[0].actual == 0
    assert manifest["target_counts"] == {"player_1_wins": 0, "player_2_wins": 1}

def test_non_played_marker_regex_does_not_match_unrelated_ret_prefixes() -> None:
    assert _NON_MATCH_RE.search("player returned after a medical timeout") is None
    assert _NON_MATCH_RE.search("6-4 RET") is not None
    assert _NON_MATCH_RE.search("match abandoned") is not None

def test_exporter_supports_sqlite_paths_with_uri_special_characters(tmp_path) -> None:
    database = tmp_path / "snapshot?copy.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE results (
            event_uid TEXT, participant_a TEXT, participant_b TEXT, score TEXT,
            comment TEXT, league TEXT, event_date TEXT, source TEXT
        );
        CREATE TABLE canonical_events (
            event_uid TEXT, league TEXT, participant_ids TEXT
        );
        CREATE TABLE participants (
            participant_id TEXT, display_name TEXT, sport TEXT
        );
        """
    )
    connection.commit()
    connection.close()

    manifest = export_sqlite(database, tmp_path / "matches.csv")
    assert manifest["rows_exported"] == 0

@pytest.mark.parametrize("collision", ["csv_database", "manifest_database", "csv_manifest"])
def test_exporter_rejects_output_path_collisions_without_mutating_source(tmp_path, collision) -> None:
    database = tmp_path / "source.sqlite"
    connection = sqlite3.connect(database)
    connection.close()
    original = database.read_bytes()
    output = tmp_path / "matches.csv"

    with pytest.raises(ValueError, match="paths"):
        if collision == "csv_database":
            export_sqlite(database, database)
        elif collision == "manifest_database":
            export_sqlite(database, output, database)
        else:
            export_sqlite(database, output, output)

    assert database.read_bytes() == original

def test_name_normalization_preserves_non_latin_scripts_and_diacritic_equivalence() -> None:
    assert _normalise_name("Márton Fucsovics") == "martonfucsovics"
    assert _normalise_name("Мария Шарапова") == "марияшарапова"
    assert _normalise_name("王蔷") == "王蔷"



def test_exporter_uses_canonical_tour_when_result_league_is_tournament_name(tmp_path) -> None:
    database = tmp_path / "snapshot.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE results (
            event_uid TEXT, participant_a TEXT, participant_b TEXT, score TEXT,
            comment TEXT, league TEXT, event_date TEXT, source TEXT
        );
        CREATE TABLE canonical_events (
            event_uid TEXT, league TEXT, participant_ids TEXT
        );
        CREATE TABLE participants (
            participant_id TEXT, display_name TEXT, sport TEXT
        );
        """
    )
    connection.execute(
        "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("ao-1", "Alice", "Bob", "6-3 6-4", "", "Australian Open", "2024-01-02", "tennis-data"),
    )
    connection.execute(
        "INSERT INTO canonical_events VALUES (?, ?, ?)",
        ("ao-1", "ATP", '["player-a", "player-b"]'),
    )
    connection.executemany(
        "INSERT INTO participants VALUES (?, ?, ?)",
        [("player-a", "Alice", "tennis"), ("player-b", "Bob", "tennis")],
    )
    connection.commit()
    connection.close()

    output = tmp_path / "matches.csv"
    manifest = export_sqlite(database, output)
    with output.open(encoding="utf-8", newline="") as handle:
        row = next(csv.DictReader(handle))

    assert row["tour"] == "ATP"
    assert row["best_of"] == "5"
    assert manifest["tour_counts"] == {"ATP": 1}


def test_exporter_does_not_guess_when_source_tour_labels_conflict(tmp_path) -> None:
    database = tmp_path / "snapshot.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE results (
            event_uid TEXT, participant_a TEXT, participant_b TEXT, score TEXT,
            comment TEXT, league TEXT, event_date TEXT, source TEXT
        );
        CREATE TABLE canonical_events (
            event_uid TEXT, league TEXT, participant_ids TEXT
        );
        CREATE TABLE participants (
            participant_id TEXT, display_name TEXT, sport TEXT
        );
        """
    )
    connection.execute(
        "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("conflict-1", "Alice", "Bob", "6-3 6-4", "", "WTA", "2024-01-02", "espn"),
    )
    connection.execute(
        "INSERT INTO canonical_events VALUES (?, ?, ?)",
        ("conflict-1", "ATP", '["player-a", "player-b"]'),
    )
    connection.executemany(
        "INSERT INTO participants VALUES (?, ?, ?)",
        [("player-a", "Alice", "tennis"), ("player-b", "Bob", "tennis")],
    )
    connection.commit()
    connection.close()

    manifest = export_sqlite(database, tmp_path / "matches.csv")
    assert manifest["tour_counts"] == {"OTHER": 1}

def test_exporter_excludes_all_rows_for_ambiguous_duplicate_event_uid(tmp_path) -> None:
    database = tmp_path / "snapshot.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE results (
            event_uid TEXT, participant_a TEXT, participant_b TEXT, score TEXT,
            comment TEXT, league TEXT, event_date TEXT, source TEXT
        );
        CREATE TABLE canonical_events (
            event_uid TEXT, league TEXT, participant_ids TEXT
        );
        CREATE TABLE participants (
            participant_id TEXT, display_name TEXT, sport TEXT
        );
        """
    )
    connection.execute(
        "INSERT INTO canonical_events VALUES (?, ?, ?)",
        ("duplicate-1", "ATP", '["player-a", "player-b"]'),
    )
    connection.executemany(
        "INSERT INTO participants VALUES (?, ?, ?)",
        [("player-a", "Alice", "tennis"), ("player-b", "Bob", "tennis")],
    )
    connection.executemany(
        "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("duplicate-1", "Alice", "Bob", "6-3 6-4", "", "ATP", "2024-01-02", "espn"),
            ("duplicate-1", "Bob", "Alice", "6-4 6-3", "", "ATP", "2024-01-02", "tennis-data"),
        ],
    )
    connection.commit()
    connection.close()

    output = tmp_path / "matches.csv"
    manifest = export_sqlite(database, output)

    assert manifest["rows_exported"] == 0
    assert manifest["rows_skipped"]["duplicate_event_uid_conflicting"] == 2
    assert manifest["duplicate_reconciliation"]["conflicting_groups"] == 1
    # Raw provenance diagnostics must include excluded rows too.
    assert manifest["league_label_counts"] == {"ATP": 2}
    assert manifest["league_label_counts_by_source"] == {
        "espn": {"ATP": 1},
        "tennis-data": {"ATP": 1},
    }
    with output.open(encoding="utf-8", newline="") as handle:
        assert list(csv.DictReader(handle)) == []


def test_exporter_reconciles_identical_cross_source_duplicates_and_keeps_provenance(tmp_path) -> None:
    database = tmp_path / "snapshot.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE results (
            event_uid TEXT, participant_a TEXT, participant_b TEXT, score TEXT,
            comment TEXT, league TEXT, event_date TEXT, source TEXT
        );
        CREATE TABLE canonical_events (
            event_uid TEXT, league TEXT, participant_ids TEXT
        );
        CREATE TABLE participants (
            participant_id TEXT, display_name TEXT, sport TEXT
        );
        """
    )
    connection.execute("INSERT INTO canonical_events VALUES (?, ?, ?)",
                       ("same-1", "ATP", '["player-a", "player-b"]'))
    connection.executemany("INSERT INTO participants VALUES (?, ?, ?)",
                           [("player-a", "Alice", "tennis"), ("player-b", "Bob", "tennis")])
    connection.executemany(
        "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("same-1", "Alice", "Bob", "6-3 6-4", "", "ATP", "2024-01-02", "espn"),
            ("same-1", "Alice", "Bob", "6-3 6-4", "", "ATP Tour", "2024-01-02", "tennis-data"),
        ],
    )
    connection.commit()
    connection.close()

    output = tmp_path / "matches.csv"
    manifest = export_sqlite(database, output)

    assert manifest["rows_exported"] == 1
    assert manifest["rows_skipped"]["duplicate_event_uid_reconciled_extra_rows"] == 1
    assert manifest["duplicate_reconciliation"]["reconciled_groups"] == 1
    assert manifest["source_counts"] == {"espn": 1, "tennis-data": 1}
    assert manifest["exported_source_counts"] == {"espn": 1, "tennis-data": 1}
    with output.open(encoding="utf-8", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["winner_id"] == "player-a"
    assert row["source"] == "multiple"
    assert row["sources"] == "espn|tennis-data"
    assert row["source_count"] == "2"
    assert row["result_league"] == "ATP | ATP Tour"


def test_exporter_quarantines_duplicate_group_when_one_copy_has_invalid_identity(tmp_path) -> None:
    database = tmp_path / "snapshot.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE results (
            event_uid TEXT, participant_a TEXT, participant_b TEXT, score TEXT,
            comment TEXT, league TEXT, event_date TEXT, source TEXT
        );
        CREATE TABLE canonical_events (
            event_uid TEXT, league TEXT, participant_ids TEXT
        );
        CREATE TABLE participants (
            participant_id TEXT, display_name TEXT, sport TEXT
        );
        """
    )
    connection.execute("INSERT INTO canonical_events VALUES (?, ?, ?)",
                       ("same-2", "ATP", '["player-a", "player-b"]'))
    connection.executemany("INSERT INTO participants VALUES (?, ?, ?)",
                           [("player-a", "Alice", "tennis"), ("player-b", "Bob", "tennis")])
    connection.executemany(
        "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("same-2", "Alice", "Bob", "6-3 6-4", "", "ATP", "2024-01-02", "espn"),
            ("same-2", "Alice", "Unknown", "6-3 6-4", "", "ATP", "2024-01-02", "other"),
        ],
    )
    connection.commit()
    connection.close()

    manifest = export_sqlite(database, tmp_path / "matches.csv")

    assert manifest["rows_exported"] == 0
    assert manifest["rows_skipped"]["duplicate_event_uid_invalid_group"] == 2
    assert manifest["duplicate_reconciliation"]["invalid_row_reasons"] == {
        "result_names_do_not_match_canonical_ids": 1
    }


def test_exporter_does_not_reconcile_same_winner_with_different_scores(tmp_path) -> None:
    database = tmp_path / "snapshot.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE results (
            event_uid TEXT, participant_a TEXT, participant_b TEXT, score TEXT,
            comment TEXT, league TEXT, event_date TEXT, source TEXT
        );
        CREATE TABLE canonical_events (
            event_uid TEXT, league TEXT, participant_ids TEXT
        );
        CREATE TABLE participants (
            participant_id TEXT, display_name TEXT, sport TEXT
        );
        """
    )
    connection.execute("INSERT INTO canonical_events VALUES (?, ?, ?)",
                       ("same-3", "ATP", '["player-a", "player-b"]'))
    connection.executemany("INSERT INTO participants VALUES (?, ?, ?)",
                           [("player-a", "Alice", "tennis"), ("player-b", "Bob", "tennis")])
    connection.executemany(
        "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("same-3", "Alice", "Bob", "6-3 6-4", "", "ATP", "2024-01-02", "espn"),
            ("same-3", "Alice", "Bob", "6-4 6-3", "", "ATP", "2024-01-02", "other"),
        ],
    )
    connection.commit()
    connection.close()

    manifest = export_sqlite(database, tmp_path / "matches.csv")

    assert manifest["rows_exported"] == 0
    assert manifest["rows_skipped"]["duplicate_event_uid_conflicting"] == 2
    assert manifest["duplicate_reconciliation"]["conflicting_groups"] == 1

