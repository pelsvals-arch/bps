# Score-engine wiring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make stored blended score distributions drive line-market probabilities in BetDash predictions instead of the `0.15` edge heuristic.

**Architecture:** Add a pure helper in `tennis/markets.py` that resolves and renormalizes requested market outcomes from a score distribution. `Trainer._market_probs` accepts an optional distribution, blends score-derived probabilities with de-vigged market probabilities using the fitted `alpha`, and falls back to current market behaviour. `_generate_predictions` passes the `blend` distribution already built for the event.

**Tech Stack:** Python 3.12, pytest, existing SQLite/Streamlit project.

**Spec:** `docs/superpowers/specs/2026-11-28-score-engine-wiring-design.md`

## Global Constraints

- Work in `.worktrees/impl` on branch `impl`; do not amend the `v1.0` release commit.
- Python `>=3.12,<3.13`; full pytest suite must stay green.
- TDD: failing test before implementation for every task.
- No schema, adapter, `FEATURES_VERSION`, or new-dependency changes.
- Commit with contextual-commits action lines.

## Review Focus

- Push lines: integer totals/handicaps must not leak a `push` outcome into predictions — Task 1 test `test_helper_drops_push_and_renormalizes`.
- Unsupported/empty distribution: must return `{}` and keep the old market fallback — Task 1 test `test_helper_returns_empty_when_no_resolvable_mass`; Task 2 test `test_market_probs_falls_back_without_score_distribution`.
- Partial market odds: with incomplete implied probabilities, score probabilities must survive — Task 2 test `test_market_probs_uses_score_probs_when_market_is_incomplete`.
- Match winner must keep its existing calibrated path — Task 2 test `test_match_winner_ignores_score_distribution`.
- Prediction generation must actually feed the blend distribution — Task 3 test `test_generate_predictions_passes_blend_distribution`.

---

### Task 1: Distribution-to-outcomes helper

**Files:**
- Modify: `src/betdash/tennis/markets.py`
- Test: `tests/tennis/test_market_probabilities_for_outcomes.py`

**Interfaces:**
- Consumes: `market_probabilities(distribution, market, line, set_index) -> dict[str, float]` from `markets.py`.
- Produces: `market_probabilities_for_outcomes(distribution, market, line, outcomes, set_index=None) -> dict[str, float]`; returns only requested outcome keys, renormalized, or `{}` when no usable mass.

- [ ] **Step 1: Write failing tests**

Create `tests/tennis/test_market_probabilities_for_outcomes.py` with:

```python
from betdash.tennis.markets import market_probabilities_for_outcomes

DIST = {
    ((6, 4), (6, 3)): 0.6,
    ((4, 6), (3, 6)): 0.3,
    ((7, 6), (6, 4)): 0.1,
}


def test_helper_renormalizes_requested_outcomes():
    got = market_probabilities_for_outcomes(DIST, "match_winner", None, {"p1", "p2"})
    assert got == {"p1": 0.7, "p2": 0.3}


def test_helper_drops_push_and_renormalizes():
    got = market_probabilities_for_outcomes(
        {((6, 6), (7, 5)): 1.0}, "total_games", 24.0, {"over", "under"}
    )
    assert set(got) == {"over", "under"}
    assert abs(sum(got.values()) - 1.0) < 1e-9


def test_helper_returns_empty_when_no_resolvable_mass():
    assert (
        market_probabilities_for_outcomes(
            {((6, 6), (7, 5)): 1.0}, "set_total", 12.0, {"over", "under"}, set_index=9
        )
        == {}
    )
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `PYTHONPATH=src .venv/bin/python -m pytest -q tests/tennis/test_market_probabilities_for_outcomes.py`
Expected: ImportError for `market_probabilities_for_outcomes`.

- [ ] **Step 3: Implement the helper**

In `src/betdash/tennis/markets.py`, define `market_probabilities_for_outcomes` with the exact signature from Interfaces. Call `market_probabilities`, keep only keys in `outcomes`, normalize their mass, and return `{}` if the total is not positive. Do not mutate the input distribution.

- [ ] **Step 4: Run tests to verify they pass**

Run: `PYTHONPATH=src .venv/bin/python -m pytest -q tests/tennis/test_market_probabilities_for_outcomes.py`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/tennis/markets.py tests/tennis/test_market_probabilities_for_outcomes.py
git commit -m "feat(tennis): resolve market outcomes from score distributions"
```

---

### Task 2: Wire the distribution into `_market_probs`

**Files:**
- Modify: `src/betdash/models/trainer.py:582-632`
- Test: `tests/models/test_trainer_score_wiring.py`

**Interfaces:**
- Consumes: `market_probabilities_for_outcomes` from Task 1; `apply_blend(p_model, p_market, alpha)`; `_implied_probs_from_outcomes`.
- Produces: `_market_probs(..., score_distribution: Mapping[ScoreAtom, float] | None = None) -> dict[str, float]`.

- [ ] **Step 1: Write failing tests**

Create `tests/models/test_trainer_score_wiring.py`:

```python
from betdash.models.trainer import Trainer

DIST = {
    ((6, 4), (6, 3)): 0.6,
    ((4, 6), (3, 6)): 0.3,
    ((7, 6), (6, 4)): 0.1,
}


def test_market_probs_uses_score_distribution_for_total():
    got = Trainer._market_probs(
        None,
        "total_points",
        21.5,
        {"over": (0.5, None), "under": (0.5, None)},
        0.6,
        None,
        alpha=0.0,
        score_distribution=DIST,
    )
    assert set(got) == {"over", "under"}
    assert got["under"] > got["over"]


def test_market_probs_blends_score_with_market_when_alpha_is_positive():
    market_only = Trainer._market_probs(
        None,
        "spread",
        1.5,
        {"p1": (2.0, None), "p2": (8.0, None)},
        0.6,
        None,
        alpha=1.0,
    )
    blended = Trainer._market_probs(
        None,
        "spread",
        1.5,
        {"p1": (2.0, None), "p2": (8.0, None)},
        0.6,
        None,
        alpha=0.5,
        score_distribution=DIST,
    )
    assert blended["p1"] < market_only["p1"]


def test_market_probs_uses_score_probs_when_market_is_incomplete():
    got = Trainer._market_probs(
        None,
        "game_handicap",
        1.5,
        {"p1": (2.0, None)},
        0.6,
        None,
        alpha=1.0,
        score_distribution=DIST,
    )
    assert set(got) == {"p1", "p2"}


def test_market_probs_falls_back_without_score_distribution():
    got = Trainer._market_probs(
        None,
        "game_handicap",
        1.5,
        {"p1": (2.0, None), "p2": (2.0, None)},
        0.6,
        None,
    )
    assert set(got) == {"p1", "p2"}
    assert abs(sum(got.values()) - 1.0) < 1e-9


def test_match_winner_ignores_score_distribution():
    base = Trainer._market_probs(None, "match_winner", None, {}, 0.65, None)
    with_dist = Trainer._market_probs(
        None, "match_winner", None, {}, 0.65, None, score_distribution=DIST
    )
    assert with_dist == base
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `PYTHONPATH=src .venv/bin/python -m pytest -q tests/models/test_trainer_score_wiring.py`
Expected: TypeError for unexpected `score_distribution`.

- [ ] **Step 3: Implement `_market_probs` change**

Add the optional `score_distribution` parameter. In the branch that currently handles `total_points`, `total_games`, `spread`, `game_handicap`, `set_handicap`, `set_game_handicap`, first try `market_probabilities_for_outcomes` using the canonical market and `line`. If it returns usable mass: when `implied` contains every requested key, blend each score probability with the corresponding implied probability via `apply_blend` and renormalize; otherwise use the score probabilities alone. If it returns `{}`, keep the existing implied-only fallback for totals and use implied probabilities without the `edge` adjustment for handicaps. Leave `match_winner` and all other branches unchanged.

- [ ] **Step 4: Run tests to verify they pass**

Run: `PYTHONPATH=src .venv/bin/python -m pytest -q tests/models/test_trainer_score_wiring.py tests/models/test_trainer.py`
Expected: all pass; `test_tennis_total_and_spread_markets_keep_working` still passes.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/models/trainer.py tests/models/test_trainer_score_wiring.py
git commit -m "feat(models): price tennis lines from score distributions"
```

---

### Task 3: Feed the blend distribution and document the behaviour

**Files:**
- Modify: `src/betdash/models/trainer.py:945-1047`
- Modify: `docs/RELEASE-1.0.md`
- Test: `tests/models/test_trainer_blend_feed.py`

**Interfaces:**
- Consumes: `_score_distribution_rows` (already returns provider rows including `blend`) and `_market_probs(..., score_distribution=...)` from Task 2.
- Produces: predictions generated with score-derived line probabilities; documentation note in `docs/RELEASE-1.0.md`.

- [ ] **Step 1: Write failing test**

Create `tests/models/test_trainer_blend_feed.py`:

```python
from datetime import datetime, timedelta, timezone

from betdash.config import Settings
from betdash.db.repository import Repository, init_db
from betdash.models.baseline import EloRating, GlickoRating
from betdash.models.trainer import Trainer
from betdash.normalize.models import CanonicalEvent

DIST = {((6, 4), (6, 3)): 1.0}


def test_generate_predictions_passes_blend_distribution(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "feed.db"))
    init_db(repo.path)
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="feed-match",
            sport="tennis",
            league="ATP",
            participant_ids=("p1", "p2"),
            start_at=datetime.now(timezone.utc) + timedelta(hours=1),
            mapping_confidence=1.0,
        )
    )
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    monkeypatch.setattr(
        trainer,
        "_score_distribution_rows",
        lambda *args, **kwargs: [{"provider": "blend", "distribution": DIST}],
    )
    seen = {}
    original = trainer._market_probs

    def capture(*args, **kwargs):
        seen.update(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(trainer, "_market_probs", capture)
    trainer._generate_predictions("run", None, {"tennis": EloRating()}, {"tennis": GlickoRating()})
    assert seen.get("score_distribution") == DIST
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src .venv/bin/python -m pytest -q tests/models/test_trainer_blend_feed.py`
Expected: assertion failure — `score_distribution` absent.

- [ ] **Step 3: Implement the feed and update docs**

In `_generate_predictions`, after `_score_distribution_rows` returns rows, select the row whose `provider == "blend"` and keep its `distribution` as a local `score_distribution`. Pass it as `score_distribution=...` to every `_market_probs` call in that method. In `docs/RELEASE-1.0.md`, replace the limitation sentence about score-engine wiring with a note that line-market predictions use the blended score distribution and de-vigged market odds via the fitted `alpha`; keep the ROI/CLV and other limitations unchanged.

- [ ] **Step 4: Run tests to verify they pass**

Run: `PYTHONPATH=src .venv/bin/python -m pytest -q tests/models/test_trainer_blend_feed.py`
Expected: 1 passed.

- [ ] **Step 5: Full suite and commit**

Run: `PYTHONPATH=src .venv/bin/python -m pytest -q`
Expected: all 455 tests pass (446 existing + 9 new). Then:

```bash
git add src/betdash/models/trainer.py docs/RELEASE-1.0.md tests/models/test_trainer_blend_feed.py
git commit -m "feat(trainer): feed blended score distribution into predictions"
```
