import json
import runpy
import sqlite3
import sys
from pathlib import Path

import pytest

import betdash.normalize.alias_generator as alias_module
from betdash.data.sackmann import ensure_sackmann_tables
from betdash.db.repository import Repository
from betdash.normalize.alias_generator import sackmann_alias_variants, write_sackmann_aliases


def _seed_db(db: Path) -> None:
    conn = sqlite3.connect(db)
    try:
        ensure_sackmann_tables(conn)
        conn.execute(
            """
            INSERT INTO sackmann_matches (
                tour, tourney_id, match_num, winner_id, loser_id,
                winner_name, loser_name, tourney_date, score
            ) VALUES ('atp', 't1', 1, 1, 2, 'Taylor Fritz', 'Rafael Nadal', '20240101', '6-4 6-4')
            """
        )
        conn.commit()
    finally:
        conn.close()


def test_alias_variants_of_single_word_and_empty_names():
    assert sackmann_alias_variants("Fritz") == {"Fritz"}
    assert sackmann_alias_variants("   ") == set()


def test_write_aliases_starts_fresh_when_existing_file_is_not_json(tmp_path):
    db = tmp_path / "aliases.db"
    _seed_db(db)
    target = tmp_path / "aliases.json"
    target.write_text("{not json", encoding="utf-8")

    written = write_sackmann_aliases(Repository(str(db)), target)

    aliases = json.loads(written.read_text(encoding="utf-8"))
    assert aliases["Taylor Fritz"] == sorted(sackmann_alias_variants("Taylor Fritz"))


def test_module_entrypoint_exits_with_main_status(tmp_path, monkeypatch):
    db = tmp_path / "main.db"
    _seed_db(db)
    output = tmp_path / "out" / "aliases.json"
    monkeypatch.setattr(
        sys,
        "argv",
        ["alias_generator", "--db", str(db), "--output", str(output), "--limit", "5"],
    )

    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(Path(alias_module.__file__)), run_name="__main__")

    assert exc.value.code == 0
    assert "Taylor Fritz" in json.loads(output.read_text(encoding="utf-8"))
