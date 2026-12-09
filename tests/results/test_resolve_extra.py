from datetime import date, datetime, timezone

from betdash.results.ingest import ResultRow
from betdash.results.resolve import _result_date, resolve_result


def _result(p1: str, p2: str, day: str) -> ResultRow:
    return ResultRow(participant_a=p1, participant_b=p2, date=day, score="6-4 6-4", league="ATP")


def test_result_date_accepts_datetime_and_date_objects():
    assert _result_date(datetime(2026, 3, 1, 23, 30, tzinfo=timezone.utc)) == date(2026, 3, 1)
    assert _result_date(date(2026, 3, 1)) == date(2026, 3, 1)


def test_resolve_gives_up_when_registry_returns_ambiguous_ids():
    class AmbiguousRegistry:
        def resolve(self, name):
            return ("id-a", "id-b")

    assert resolve_result(_result("A", "B", "2026-03-01"), [], AmbiguousRegistry()) is None


def test_resolve_gives_up_when_registry_returns_nothing():
    class EmptyRegistry:
        def resolve(self, name):
            return None

    assert resolve_result(_result("A", "B", "2026-03-01"), [], EmptyRegistry()) is None
