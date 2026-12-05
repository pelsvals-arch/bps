from __future__ import annotations

import zipfile

import pytest

from betdash.db.repository import Repository
from betdash.results.ingest import (
    _excel_serial_to_date,
    _xlsx_rows,
    ingest_tennis_results_report,
    parse_tennis_results,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-03-01", "2026-03-01"),
        ("01/03/2026", "01/03/2026"),
        ("46023", "2026-01-01"),
        ("1", "1"),
        ("not-a-date", "not-a-date"),
    ],
)
def test_excel_serial_to_date_preserves_non_serials(raw, expected):
    assert _excel_serial_to_date(raw) == expected


def test_parse_tennis_results_uses_sets_and_comment_fallbacks(tmp_path):
    path = tmp_path / "results.csv"
    path.write_text(
        "Date,Winner,Loser,Wsets,Lsets,Tournament,Comment\n"
        "2026-03-01,Player A,Player B,2,0,ATP,\n"
        ",  # malformed row with missing columns\n"
        "2026-03-02,Player C,Player D,,,ATP,\n"
        "2026-03-03,Player E,Player F,,,ATP,Completed\n",
        encoding="utf-8",
    )

    rows = parse_tennis_results(path)

    assert len(rows) == 2
    assert rows[0].score == "2-0"
    assert rows[0].comment == ""
    assert rows[1].score == ""
    assert rows[1].comment == "Completed"


def test_parse_tennis_results_xlsx_reads_shared_and_inline_strings(tmp_path):
    path = tmp_path / "results.xlsx"
    strings = [
        "Date",
        "Winner",
        "Loser",
        "Score",
        "Tournament",
        "01/03/2026",
        "Player A",
        "Player B",
        "6-4 6-4",
        "ATP",
    ]
    shared = "".join(f'<si><t>{value}</t></si>' for value in strings)
    cells = "".join(f'<c r="{chr(65 + i)}1" t="s"><v>{i}</v></c>' for i in range(5))
    row_cells = "".join(f'<c r="{chr(65 + i)}2" t="s"><v>{5 + i}</v></c>' for i in range(5))
    sheet = (
        '<?xml version="1.0"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData><row r="1">{cells}'
        '<c r="F1" t="inlineStr"><is><t>Comment</t></is></c></row>'
        f'<row r="2">{row_cells}'
        '<c r="F2" t="inlineStr"><is><t>RET</t></is></c></row>'
        "</sheetData></worksheet>"
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(
            "xl/sharedStrings.xml",
            '<?xml version="1.0"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"{shared}</sst>",
        )
        z.writestr("xl/worksheets/sheet1.xml", sheet)

    rows = parse_tennis_results(path)

    assert _xlsx_rows(path)[0]["Comment"] == "RET"
    assert len(rows) == 1
    row = rows[0]
    assert row.participant_a == "Player A"
    assert row.participant_b == "Player B"
    assert row.date == "01/03/2026"
    assert row.score == "6-4 6-4"
    assert row.league == "ATP"
    assert row.source == "tennis-data"
    assert row.comment == "RET"


def test_ingest_creates_missing_events_and_counts_duplicates(tmp_path):
    repo = Repository(str(tmp_path / "bet.sqlite"))
    path = tmp_path / "results.csv"
    path.write_text(
        "Date,Winner,Loser,Score,Tournament\n"
        "01/03/2026,Player A,Player B,6-4 6-4,ATP\n",
        encoding="utf-8",
    )

    first = ingest_tennis_results_report(path, repo, create_missing_events=True)
    second = ingest_tennis_results_report(path, repo, create_missing_events=True)

    assert first.stored == 1
    assert first.matched == 1
    assert first.errors == []
    assert second.stored == 0
    assert second.duplicates == 1
    assert len(repo.events_for_resolution()) == 1
