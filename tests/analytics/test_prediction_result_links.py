from __future__ import annotations

import json
from datetime import date, timedelta

from _sqlite import sqlite_connection
from betdash.analytics.prediction_links import link_prediction_results
from betdash.analytics.prediction_outcomes import backfill_prediction_outcomes
from betdash.db.repository import SCHEMA_PATH, Repository, init_db
from betdash.normalize.models import CanonicalEvent
from betdash.results.ingest import ResultRow


def test_link_prediction_results_scores_outcome_when_uids_differ(tmp_path):
    db = tmp_path / "links.db"
    init_db(str(db))
    repo = Repository(str(db))
    prediction_uid = "prediction-event"
    result_uid = "result-event"
    with repo._connect() as conn:
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (
                prediction_uid,
                "tennis",
                "ATP",
                json.dumps(["name:Andrey Rublev", "name:Daniil Medvedev"]),
                "2026-01-02T10:00:00Z",
                1.0,
            ),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,observed_at) "
            "VALUES (?,?,?,?,?,?)",
            ("p1", prediction_uid, "match_winner", "p1", 0.6, "2026-01-02T09:00:00Z"),
        )
        conn.execute(
            "INSERT INTO results (event_uid,participant_a,participant_b,score,league,event_date,source) "
            "VALUES (?,?,?,?,?,?,?)",
            (result_uid, "Rublev A.", "Medvedev D.", "2-0", "ATP", "2026-01-02", "tennis-data"),
        )

    report = link_prediction_results(repo)
    assert report["linked"] == 1
    assert backfill_prediction_outcomes(repo)["settled"] == 1
    with repo._connect() as conn:
        row = conn.execute(
            "SELECT actual FROM prediction_outcomes WHERE prediction_id='p1'"
        ).fetchone()
    assert row["actual"] == 1


def test_legacy_db_gains_link_table_from_init_db(tmp_path):
    db = tmp_path / "legacy.db"
    init_db(str(db))
    with sqlite_connection(db) as conn:
        conn.execute("DROP TABLE prediction_result_links")
    repo = Repository(str(db))
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (
                "legacy-pred",
                "tennis",
                "ATP",
                json.dumps(["name:Novak Djokovic", "name:Carlos Alcaraz"]),
                "2026-01-03T10:00:00Z",
                1.0,
            ),
        )
        conn.execute(
            "INSERT INTO results (event_uid,participant_a,participant_b,score,league,event_date,source) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                "legacy-result",
                "Djokovic N.",
                "Alcaraz C.",
                "2-0",
                "ATP",
                "2026-01-03",
                "tennis-data",
            ),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,observed_at) "
            "VALUES (?,?,?,?,?,?)",
            ("legacy-p", "legacy-pred", "match_winner", "p1", 0.6, "2026-01-03T09:00:00Z"),
        )
    init_db(str(db))
    assert link_prediction_results(repo)["linked"] == 1


def test_prediction_result_links_ddl_has_single_source():
    ddl = "CREATE TABLE IF NOT EXISTS prediction_result_links"
    assert ddl in SCHEMA_PATH.read_text(encoding="utf-8")

    root = SCHEMA_PATH.parent
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if ddl in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_alias_reverse_ignores_unreadable_and_malformed_alias_files(tmp_path, monkeypatch):
    from betdash.analytics import prediction_links
    from betdash.normalize.registry import normalize_name

    monkeypatch.setattr(prediction_links, "DEFAULT_ALIAS_PATH", tmp_path / "missing.json")
    prediction_links.clear_alias_cache()
    try:
        assert prediction_links._alias_reverse() == {}

        alias_path = tmp_path / "aliases.json"
        alias_path.write_text(
            json.dumps({"Canonical Name": "not-a-list", "Other Name": ["Alias Name"]}),
            encoding="utf-8",
        )
        monkeypatch.setattr(prediction_links, "DEFAULT_ALIAS_PATH", alias_path)
        prediction_links.clear_alias_cache()

        reverse = prediction_links._alias_reverse()

        assert reverse == {normalize_name("Alias Name"): normalize_name("Other Name")}
    finally:
        prediction_links.clear_alias_cache()


def test_day_parses_iso_and_slash_dates_and_rejects_garbage():
    from datetime import date

    from betdash.analytics.prediction_links import _day

    assert _day("") is None
    assert _day("2026-01-02T10:00:00Z") == date(2026, 1, 2)
    assert _day("02/01/2026") == date(2026, 1, 2)
    assert _day("garbage") is None


def test_link_prediction_results_ignores_results_outside_window(tmp_path):
    db = tmp_path / "links.db"
    init_db(str(db))
    repo = Repository(str(db))
    with repo._connect() as conn:
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (
                "windowed",
                "tennis",
                "ATP",
                json.dumps(["name:Andrey Rublev", "name:Daniil Medvedev"]),
                "2026-01-02T10:00:00Z",
                1.0,
            ),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,observed_at) "
            "VALUES (?,?,?,?,?,?)",
            ("p1", "windowed", "match_winner", "p1", 0.6, "2026-01-02T09:00:00Z"),
        )
        # Same players months away: outside the ±1 day window, must not link.
        conn.execute(
            "INSERT INTO results (event_uid,participant_a,participant_b,score,league,event_date,source) "
            "VALUES (?,?,?,?,?,?,?)",
            ("espn:far", "Rublev A.", "Medvedev D.", "2-0", "ATP", "2026-05-01", "tennis-data"),
        )

    report = link_prediction_results(repo)

    assert report == {"linked": 0, "skipped": 1}
    with repo._connect() as conn:
        n = conn.execute("SELECT COUNT(*) AS n FROM prediction_result_links").fetchone()["n"]
    assert n == 0


def test_link_prediction_results_still_matches_legacy_slash_dates(tmp_path):
    db = tmp_path / "links.db"
    init_db(str(db))
    repo = Repository(str(db))
    with repo._connect() as conn:
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (
                "legacy-date",
                "tennis",
                "ATP",
                json.dumps(["name:Andrey Rublev", "name:Daniil Medvedev"]),
                "2026-01-02T10:00:00Z",
                1.0,
            ),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,observed_at) "
            "VALUES (?,?,?,?,?,?)",
            ("p1", "legacy-date", "match_winner", "p1", 0.6, "2026-01-02T09:00:00Z"),
        )
        conn.execute(
            "INSERT INTO results (event_uid,participant_a,participant_b,score,league,event_date,source) "
            "VALUES (?,?,?,?,?,?,?)",
            ("espn:old", "Rublev A.", "Medvedev D.", "2-0", "ATP", "02/01/2026", "tennis-data"),
        )

    assert link_prediction_results(repo)["linked"] == 1


def test_link_prediction_results_tolerates_day_offset(tmp_path):
    db = tmp_path / "links.db"
    init_db(str(db))
    repo = Repository(str(db))
    with repo._connect() as conn:
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (
                "late-night",
                "tennis",
                "ATP",
                json.dumps(["name:Andrey Rublev", "name:Daniil Medvedev"]),
                "2026-01-02T23:30:00Z",
                1.0,
            ),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,observed_at) "
            "VALUES (?,?,?,?,?,?)",
            ("p1", "late-night", "match_winner", "p1", 0.6, "2026-01-02T22:00:00Z"),
        )
        conn.execute(
            "INSERT INTO results (event_uid,participant_a,participant_b,score,league,event_date,source) "
            "VALUES (?,?,?,?,?,?,?)",
            ("espn:9", "Rublev A.", "Medvedev D.", "2-0", "ATP", "2026-01-03", "tennis-data"),
        )

    assert link_prediction_results(repo)["linked"] == 1


def test_link_prediction_results_matches_cyrillic_names(tmp_path):
    db = tmp_path / "links.db"
    init_db(str(db))
    repo = Repository(str(db))
    with repo._connect() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS sackmann_matches "
            "(tour TEXT, winner_name TEXT, loser_name TEXT)"
        )
        conn.execute(
            "INSERT INTO sackmann_matches (tour, winner_name, loser_name) VALUES (?,?,?)",
            ("atp", "Andrej Djokic", "Nina Zabrdac"),
        )
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (
                "cyr-event",
                "tennis",
                "ATP",
                json.dumps(["name:джокич а", "name:забрдач н"]),
                "2026-01-02T10:00:00Z",
                1.0,
            ),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,observed_at) "
            "VALUES (?,?,?,?,?,?)",
            ("p1", "cyr-event", "match_winner", "p1", 0.6, "2026-01-02T09:00:00Z"),
        )
        conn.execute(
            "INSERT INTO results (event_uid,participant_a,participant_b,score,league,event_date,source) "
            "VALUES (?,?,?,?,?,?,?)",
            ("espn:77", "Andrej Djokic", "Nina Zabrdac", "2-0", "ATP", "2026-01-02", "espn"),
        )

    assert link_prediction_results(repo)["linked"] == 1


def test_link_prediction_results_skips_unusable_rows(tmp_path):
    db = tmp_path / "links.db"
    init_db(str(db))
    repo = Repository(str(db))
    with repo._connect() as conn:
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (
                "bad-result",
                "tennis",
                "ATP",
                json.dumps(["name:A", "name:B"]),
                "2026-01-02T10:00:00Z",
                1.0,
            ),
        )
        conn.execute(
            "INSERT INTO results (event_uid,participant_a,participant_b,score,league,event_date,source) "
            "VALUES (?,?,?,?,?,?,?)",
            ("bad-result", "A", "B", "2-0", "ATP", "not-a-date", "src"),
        )
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            ("bad-json", "tennis", "ATP", "not-json", "2026-01-02T10:00:00Z", 1.0),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,observed_at) "
            "VALUES (?,?,?,?,?,?)",
            ("p1", "bad-json", "match_winner", "p1", 0.6, "2026-01-02T09:00:00Z"),
        )
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            ("solo", "tennis", "ATP", json.dumps(["name:A"]), "2026-01-02T10:00:00Z", 1.0),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,observed_at) "
            "VALUES (?,?,?,?,?,?)",
            ("p2", "solo", "match_winner", "p1", 0.6, "2026-01-02T09:00:00Z"),
        )
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (
                "no-match",
                "tennis",
                "ATP",
                json.dumps(["name:X", "name:Y"]),
                "2026-01-02T10:00:00Z",
                1.0,
            ),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,observed_at) "
            "VALUES (?,?,?,?,?,?)",
            ("p3", "no-match", "match_winner", "p1", 0.6, "2026-01-02T09:00:00Z"),
        )

    assert link_prediction_results(repo) == {"linked": 0, "skipped": 3}


def test_resolver_prefers_result_name_over_cyrillic_canonical(tmp_path):
    from betdash.analytics.prediction_links import _resolver_for

    repo = Repository(str(tmp_path / "resolver.sqlite"))
    repo.save_result(
        "te:1",
        ResultRow(
            participant_a="Adams J.",
            participant_b="Desai N.",
            date="2026-12-24",
            score="2-0",
            league="ATP",
        ),
    )
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="ev1",
            sport="tennis",
            league="ATP",
            participant_ids=("адамс джасмин", "десаи н"),
            start_at="2026-12-24T12:00:00+00:00",
            mapping_confidence=0.99,
        )
    )

    resolver = _resolver_for(repo)

    assert resolver is not None
    assert resolver.resolve("адамс джасмин").canonical_name == "Adams J."
    assert resolver.resolve("десаи н").canonical_name == "Desai N."


def test_resolver_falls_back_to_canonical_event_names(tmp_path):
    from betdash.analytics.prediction_links import _resolver_for

    repo = Repository(str(tmp_path / "resolver.sqlite"))
    # No Sackmann corpus names; the canonical event is the source of truth.
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="espn:e1",
            sport="tennis",
            league="ATP",
            participant_ids=("Djokovic N.", "Sinner J."),
            start_at="2026-12-24T12:00:00+00:00",
            mapping_confidence=0.99,
        )
    )

    resolver = _resolver_for(repo)

    assert resolver is not None
    resolved = resolver.resolve("Djokovic N.")
    assert resolved is not None


def test_resolver_for_returns_none_without_path():
    from betdash.analytics.prediction_links import _resolver_for

    assert _resolver_for(object()) is None
    assert _resolver_for(None) is None


def test_resolved_key_survives_resolver_errors():
    from betdash.analytics.prediction_links import _resolved_key

    class Boom:
        def resolve(self, key):
            raise RuntimeError("nope")

    cache: dict[str, str] = {}

    assert _resolved_key("Roger Federer", Boom(), cache) == "roger federer"
    assert cache["roger federer"] == "roger federer"


def test_link_prediction_results_skips_future_matches(tmp_path):
    db = tmp_path / "links.db"
    init_db(str(db))
    repo = Repository(str(db))
    future = date.today() + timedelta(days=1)
    with repo._connect() as conn:
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (
                "future",
                "tennis",
                "ATP",
                json.dumps(["name:Andrey Rublev", "name:Daniil Medvedev"]),
                future.isoformat() + "T10:00:00Z",
                1.0,
            ),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,observed_at) "
            "VALUES (?,?,?,?,?,?)",
            ("p1", "future", "match_winner", "p1", 0.6, "2026-01-02T09:00:00Z"),
        )
        conn.execute(
            "INSERT INTO results (event_uid,participant_a,participant_b,score,league,event_date,source) "
            "VALUES (?,?,?,?,?,?,?)",
            ("espn:1", "Rublev A.", "Medvedev D.", "2-0", "ATP", future.isoformat(), "tennis-data"),
        )

    report = link_prediction_results(repo)

    assert report["linked"] == 0
    assert report["skipped"] == 1


def test_link_prediction_results_skips_unparsable_start(tmp_path):
    db = tmp_path / "links.db"
    init_db(str(db))
    repo = Repository(str(db))
    with repo._connect() as conn:
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            ("nostart", "tennis", "ATP", json.dumps(["name:A", "name:B"]), "", 1.0),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,observed_at) "
            "VALUES (?,?,?,?,?,?)",
            ("p1", "nostart", "match_winner", "p1", 0.6, "2026-01-02T09:00:00Z"),
        )

    assert link_prediction_results(repo)["linked"] == 0


def test_resolved_key_returns_cached_value():
    from betdash.analytics.prediction_links import _resolved_key

    cache = {"roger federer": "Roger Federer".lower()}
    called = []

    class Boom:
        def resolve(self, key):  # pragma: no cover - must not be called
            called.append(key)
            raise RuntimeError("nope")

    assert _resolved_key("Roger Federer", Boom(), cache) == "roger federer"
    assert called == []


def test_link_prediction_results_does_not_hold_write_lock_while_resolving(tmp_path, monkeypatch):
    import sqlite3

    from betdash.analytics import prediction_links

    db = tmp_path / "links.db"
    init_db(str(db))
    repo = Repository(str(db))
    pairs = [
        ("Alpha One", "Bravo Two", "event-a"),
        ("Charlie Three", "Delta Four", "event-b"),
    ]
    with repo._connect() as conn:
        conn.execute("CREATE TABLE concurrency_probe (n INTEGER)")
        for index, (player_a, player_b, uid) in enumerate(pairs, 1):
            conn.execute(
                "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
                "VALUES (?,?,?,?,?,?)",
                (
                    uid,
                    "tennis",
                    "ATP",
                    json.dumps([f"name:{player_a}", f"name:{player_b}"]),
                    "2026-01-02T10:00:00Z",
                    1.0,
                ),
            )
            conn.execute(
                "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,observed_at) "
                "VALUES (?,?,?,?,?,?)",
                (f"p{index}", uid, "match_winner", "p1", 0.6, "2026-01-02T09:00:00Z"),
            )
            conn.execute(
                "INSERT INTO results (event_uid,participant_a,participant_b,score,league,event_date,source) "
                "VALUES (?,?,?,?,?,?,?)",
                (f"result-{index}", player_a, player_b, "2-0", "ATP", "2026-01-02", "tennis-data"),
            )

    original_resolved_key = prediction_links._resolved_key
    lock_errors: list[str] = []
    probe_calls = 0

    def probing_resolved_key(value, resolver, cache):
        nonlocal probe_calls
        probe_calls += 1
        side = sqlite3.connect(str(db), timeout=0)
        try:
            side.execute("PRAGMA busy_timeout=0")
            side.execute("INSERT INTO concurrency_probe (n) VALUES (?)", (probe_calls,))
            side.commit()
        except sqlite3.OperationalError as exc:
            lock_errors.append(str(exc))
        finally:
            side.close()
        return original_resolved_key(value, resolver, cache)

    monkeypatch.setattr(prediction_links, "_resolved_key", probing_resolved_key)

    report = link_prediction_results(repo)

    assert report["linked"] == 2
    assert probe_calls > 0
    assert lock_errors == []
