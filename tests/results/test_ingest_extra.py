from __future__ import annotations

import csv
import zipfile
from pathlib import Path

import pytest

from betdash.results import ingest
from betdash.results.ingest import (
    _get,
    _iter_result_files,
    _xlsx_rows,
    _xlsx_shared_strings,
    ingest_tennis_results_report,
    parse_tennis_results,
)

_NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def _sheet(rows: str) -> str:
    return f"<worksheet {_NS}><sheetData>{rows}</sheetData></worksheet>"


def _write_xlsx(
    path: Path,
    *,
    sheet_name: str | None = "xl/worksheets/sheet1.xml",
    sheet_xml: str | None = None,
    shared: str | None = None,
) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        if sheet_name is not None:
            archive.writestr(sheet_name, sheet_xml if sheet_xml is not None else _sheet(""))
        if shared is not None:
            archive.writestr("xl/sharedStrings.xml", shared)
    return path


def _header_row() -> str:
    return (
        '<row r="1">'
        '<c r="A1" t="inlineStr"><is><t>Date</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>Winner</t></is></c>'
        '<c r="C1" t="inlineStr"><is><t>Loser</t></is></c>'
        '<c r="D1" t="inlineStr"><is><t>Score</t></is></c>'
        "</row>"
    )


class _Repo:
    def __init__(
        self,
        events: list | None = None,
        *,
        save_result_result: bool = True,
        fail_upsert: bool = False,
        fail_save: bool = False,
    ) -> None:
        self.events = list(events or [])
        self.save_result_result = save_result_result
        self.fail_upsert = fail_upsert
        self.fail_save = fail_save
        self.saved: list[tuple[str, object]] = []

    def events_for_resolution(self) -> list:
        return list(self.events)

    def upsert_canonical_event(self, event: object) -> None:
        if self.fail_upsert:
            raise RuntimeError("upsert failed")
        self.events.append(event)

    def save_result(self, *, event_uid: str, result: object) -> bool:
        if self.fail_save:
            raise RuntimeError("save failed")
        self.saved.append((event_uid, result))
        return self.save_result_result


def _csv_file(tmp_path: Path, name: str = "results.csv", date: str = "2026-01-01") -> Path:
    path = tmp_path / name
    path.write_text(f"Date,Winner,Loser,Score\n{date},A,B,6-4 6-3\n", encoding="utf-8")
    return path


def test_get_skips_non_string_keys_and_matches_case_insensitively() -> None:
    row = {1: "ignored", " Winner ": " Nadal ", "Loser": ""}
    assert _get(row, "winner") == "Nadal"
    assert _get(row, "loser") == ""
    assert _get({}, "date") == ""


def test_shared_strings_missing_file_is_empty(tmp_path: Path) -> None:
    path = _write_xlsx(tmp_path / "book.xlsx")
    with zipfile.ZipFile(path) as archive:
        assert _xlsx_shared_strings(archive) == []


def test_xlsx_rows_pick_first_sheet_when_sheet1_is_missing(tmp_path: Path) -> None:
    path = _write_xlsx(
        tmp_path / "book.xlsx",
        sheet_name="xl/worksheets/sheet2.xml",
        sheet_xml=_sheet(_header_row()),
    )
    assert _xlsx_rows(path) == []


def test_xlsx_rows_without_any_sheet_are_empty(tmp_path: Path) -> None:
    path = _write_xlsx(tmp_path / "book.xlsx", sheet_name=None, shared="<sst />")
    assert _xlsx_rows(path) == []


def test_xlsx_rows_skip_bad_cells_and_invalid_shared_indexes(tmp_path: Path) -> None:
    rows = (
        _header_row() + '<row r="2">'
        '<c r="1"><v>10</v></c>'
        '<c r="A2"></c>'
        '<c r="B2" t="s"><v>99</v></c>'
        "</row>" + '<row r="3"></row>' + '<row r="4">'
        '<c r="A4"><v>2026-02-03</v></c>'
        '<c r="B4" t="inlineStr"><is><t>A</t></is></c>'
        '<c r="C4" t="inlineStr"><is><t>B</t></is></c>'
        '<c r="D4" t="inlineStr"><is><t>6-4 6-3</t></is></c>'
        "</row>"
    )
    path = _write_xlsx(
        tmp_path / "book.xlsx",
        sheet_xml=_sheet(rows),
        shared=f"<sst {_NS}><si><t>shared</t></si></sst>",
    )

    parsed = _xlsx_rows(path)

    # The row with only an invalid shared-string cell survives with raw text.
    assert len(parsed) == 2
    assert parsed[0] == {"Date": "", "Winner": "99"}
    assert parsed[1]["Date"] == "2026-02-03"
    assert parsed[1]["Winner"] == "A"


def test_parse_tennis_results_reads_xlsx(tmp_path: Path) -> None:
    rows = (
        _header_row() + '<row r="2">'
        '<c r="A2"><v>2026-01-01</v></c>'
        '<c r="B2" t="inlineStr"><is><t>A</t></is></c>'
        '<c r="C2" t="inlineStr"><is><t>B</t></is></c>'
        '<c r="D2" t="inlineStr"><is><t>6-4 6-3</t></is></c>'
        "</row>"
    )
    path = _write_xlsx(tmp_path / "book.xlsx", sheet_xml=_sheet(rows))

    parsed = parse_tennis_results(path)

    assert len(parsed) == 1
    assert parsed[0].participant_a == "A"
    assert parsed[0].date == "2026-01-01"


def test_iter_result_files_filters_directories(tmp_path: Path) -> None:
    (tmp_path / "a.csv").write_text("x")
    (tmp_path / "b.xlsx").write_text("x")
    (tmp_path / "c.txt").write_text("x")
    assert [p.name for p in _iter_result_files(tmp_path)] == ["a.csv", "b.xlsx"]
    single = tmp_path / "c.txt"
    assert _iter_result_files(single) == [single]


def test_report_without_events_reports_and_counts_unmatched(tmp_path: Path) -> None:
    report = ingest_tennis_results_report(_csv_file(tmp_path), _Repo())
    assert report.errors
    assert "no_canonical_events" in report.errors[0]
    assert report.parsed == 1
    assert report.unmatched == 1


def test_report_creates_events_and_stores_results(tmp_path: Path) -> None:
    repo = _Repo()
    report = ingest_tennis_results_report(_csv_file(tmp_path), repo, create_missing_events=True)
    assert report.matched == 1
    assert report.stored == 1
    assert len(repo.saved) == 1


def test_report_accepts_iso_dates_when_formats_do_not_match(tmp_path: Path) -> None:
    repo = _Repo()
    report = ingest_tennis_results_report(
        _csv_file(tmp_path, date="2026-01-01T10:00:00"),
        repo,
        create_missing_events=True,
    )
    assert report.stored == 1


def test_report_records_parse_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(path: object) -> list:
        raise ValueError("bad file")

    monkeypatch.setattr(ingest, "parse_tennis_results", broken)
    report = ingest_tennis_results_report(_csv_file(tmp_path), _Repo())
    assert any("parse_error" in error for error in report.errors)


def test_report_records_resolve_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(result: object, events: object, registry: object = None) -> str:
        raise RuntimeError("cannot resolve")

    monkeypatch.setattr(ingest, "resolve_result", broken)
    report = ingest_tennis_results_report(_csv_file(tmp_path), _Repo(events=[object()]))
    assert any("resolve_error" in error for error in report.errors)


def test_report_records_event_creation_errors(tmp_path: Path) -> None:
    repo = _Repo(fail_upsert=True)
    report = ingest_tennis_results_report(_csv_file(tmp_path), repo, create_missing_events=True)
    assert any("create_event_error" in error for error in report.errors)
    assert report.unmatched == 1


def test_report_records_store_errors_and_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ingest, "resolve_result", lambda *a, **k: "E1")
    failing = ingest_tennis_results_report(
        _csv_file(tmp_path), _Repo(events=[object()], fail_save=True)
    )
    assert any("store_error" in error for error in failing.errors)

    duplicate = ingest_tennis_results_report(
        _csv_file(tmp_path), _Repo(events=[object()], save_result_result=False)
    )
    assert duplicate.duplicates == 1
    assert duplicate.stored == 0


def test_report_falls_back_when_csv_row_count_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = csv.DictReader
    calls = {"n": 0}

    def flaky(*args: object, **kwargs: object):
        calls["n"] += 1
        if calls["n"] > 1:
            raise OSError("count failed")
        return real(*args, **kwargs)

    monkeypatch.setattr(ingest.csv, "DictReader", flaky)
    report = ingest_tennis_results_report(_csv_file(tmp_path), _Repo())
    assert report.total_rows == 1
