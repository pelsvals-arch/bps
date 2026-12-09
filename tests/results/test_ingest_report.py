from __future__ import annotations

import zipfile
from datetime import datetime, timezone

from betdash.db.repository import Repository
from betdash.normalize.models import CanonicalEvent
from betdash.results.ingest import ingest_tennis_results_report

_NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def _event() -> CanonicalEvent:
    return CanonicalEvent(
        event_uid="e1",
        sport="tennis",
        league="ATP",
        participant_ids=("Djokovic N.", "Alcaraz C."),
        start_at=datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc),
        mapping_confidence=1.0,
    )


def _write_results_xlsx(path):
    def cell(ref: str, value: str) -> str:
        return f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'

    sheet = (
        f"<worksheet {_NS}><sheetData>"
        "<row r=\"1\">"
        + cell("A1", "Date")
        + cell("B1", "Winner")
        + cell("C1", "Loser")
        + cell("D1", "Score")
        + "</row>"
        '<row r="2">'
        '<c r="A2"><v>2026-03-01</v></c>'
        + cell("B2", "Djokovic N.")
        + cell("C2", "Alcaraz C.")
        + cell("D2", "6-4 6-4")
        + "</row>"
        "</sheetData></worksheet>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
    return path


def test_ingest_report_counts(tmp_path):
    repo = Repository(str(tmp_path / "bet.sqlite"))
    repo.upsert_canonical_event(_event())
    csv_path = tmp_path / "r.csv"
    csv_path.write_text(
        "Date,Winner,Loser,Score,Tournament\n2026-03-01,Djokovic N.,Alcaraz C.,6-4 6-4,ATP\n2026-03-01,Nadal R.,Alcaraz C.,6-4 6-4,ATP\n",
        encoding="utf-8",
    )
    report = ingest_tennis_results_report(csv_path, repo)
    d = report.as_dict()
    assert d["parsed"] == 2
    assert d["stored"] == 1
    assert d["matched"] == 1
    assert d["unmatched"] == 1
    assert int(report) == 1


def test_ingest_report_counts_xlsx_rows(tmp_path):
    repo = Repository(str(tmp_path / "bet.sqlite"))
    repo.upsert_canonical_event(_event())
    xlsx_path = _write_results_xlsx(tmp_path / "r.xlsx")

    report = ingest_tennis_results_report(xlsx_path, repo)

    assert report.total_rows == 1
    assert report.as_dict()["stored"] == 1
