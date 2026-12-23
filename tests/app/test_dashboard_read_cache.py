from __future__ import annotations

import json

import pytest

from betdash.app.dashboard import StreamlitRuntime, _reset_runtime_for_tests
from betdash.config import Settings


@pytest.fixture(autouse=True)
def _reset_runtime():
    _reset_runtime_for_tests()
    yield
    _reset_runtime_for_tests()


def _seed_event(
    repo, uid: str, players: tuple[str, str], start: str = "2099-01-01T10:00:00Z"
) -> None:
    with repo._connect() as conn:
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (uid, "tennis", "ATP", json.dumps(list(players)), start, 1.0),
        )


def test_read_cache_reuses_feed_between_calls(tmp_path):
    db = tmp_path / "cache.db"
    repo = __import__("betdash.db.repository", fromlist=["Repository"]).Repository(str(db))
    _seed_event(repo, "cached-event", ("name:Andrey Rublev", "name:Daniil Medvedev"))
    rt = StreamlitRuntime(settings=Settings(db_path=str(db)), adapters=[])
    calls = []
    original = rt._opportunity_feed_uncached

    def counting():
        calls.append(1)
        return original()

    rt._opportunity_feed_uncached = counting  # type: ignore[method-assign]

    first = rt.opportunity_feed()
    second = rt.opportunity_feed()

    assert len(calls) == 1
    assert first == second
    # The cached list is copied, so callers cannot mutate cache state.
    first.append({"event": "injected"})
    assert rt.opportunity_feed() == second


def test_clear_read_cache_forces_recompute(tmp_path):
    db = tmp_path / "cache.db"
    repo = __import__("betdash.db.repository", fromlist=["Repository"]).Repository(str(db))
    _seed_event(repo, "cleared-event", ("name:Jannik Sinner", "name:Carlos Alcaraz"))
    rt = StreamlitRuntime(settings=Settings(db_path=str(db)), adapters=[])
    calls = []
    original = rt._model_predictions_uncached

    def counting(limit: int = 200):
        calls.append(limit)
        return original(limit)

    rt._model_predictions_uncached = counting  # type: ignore[method-assign]

    rt.model_predictions()
    rt.clear_read_cache()
    rt.model_predictions(limit=200)

    assert len(calls) == 2


def test_market_depth_cache_keyed_by_event_uid(tmp_path):
    db = tmp_path / "cache.db"
    repo = __import__("betdash.db.repository", fromlist=["Repository"]).Repository(str(db))
    _seed_event(repo, "depth-a", ("name:Andrey Rublev", "name:Daniil Medvedev"))
    _seed_event(repo, "depth-b", ("name:Jannik Sinner", "name:Carlos Alcaraz"))
    rt = StreamlitRuntime(settings=Settings(db_path=str(db)), adapters=[])
    calls = []
    original = rt._market_depth_uncached

    def counting(event_uid=None):
        calls.append(event_uid)
        return original(event_uid)

    rt._market_depth_uncached = counting  # type: ignore[method-assign]

    rt.market_depth("depth-a")
    rt.market_depth("depth-a")
    rt.market_depth("depth-b")

    assert calls == ["depth-a", "depth-b"]
