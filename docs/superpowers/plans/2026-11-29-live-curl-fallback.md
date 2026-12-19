# SofaScore Live Curl Fallback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restore live scoreboard data when SofaScore blocks Python's HTTP client but accepts system curl.

**Architecture:** Add a stdlib `subprocess`-based curl opener and a fallback wrapper around the existing `_load_live_events`. Keep parsing, TTL cache, last-good fallback, and dashboard rendering unchanged. No new Python dependencies.

**Tech Stack:** Python 3.12, stdlib `subprocess`, pytest.

**Spec:** `docs/superpowers/specs/2026-11-29-live-curl-fallback-design.md`

## Global Constraints

- Python >=3.12,<3.13.
- No new runtime dependencies.
- No shell=True and no user-controlled command arguments.
- No schema, adapter, model, FEATURES_VERSION, or GitHub changes.
- Full pytest suite green; TDD; contextual commits.

## Review Focus

- urllib 403 falls back to curl and returns parsed rows.
- Custom openers in tests remain isolated and do not trigger a real curl call.
- Missing/failed curl still returns `[]` without raising.
- Cached fetch also benefits from the fallback.
- Existing TTL and stale fallback behavior stay unchanged.

---

### Task 1: Curl fallback for SofaScore live feed

**Files:**
- Modify: `src/betdash/live/sofascore.py`
- Test: `tests/live/test_sofascore.py`

**Interfaces:**
- Consumes: `_load_live_events(sport, opener)` and `fetch_live_events_cached` cache.
- Produces: `fetch_live_events(sport, opener=None)` and `fetch_live_events_cached(..., opener=None)`; custom openers keep current behavior.

- [ ] **Step 1: Write failing tests**

Add to `tests/live/test_sofascore.py`:

```python
def test_default_fetch_falls_back_to_curl(monkeypatch):
    import subprocess
    import betdash.live.sofascore as sofascore

    def blocked(url, timeout=None):
        raise OSError("403")

    def fake_run(args, **kwargs):
        assert args[0] == "curl"
        assert "events/live" in args[-1]
        return subprocess.CompletedProcess(
            args, 0, json.dumps({"events": [_event(11, "Sinner", "Fritz")]}).encode(), b""
        )

    monkeypatch.setattr(sofascore, "urlopen", blocked)
    monkeypatch.setattr(sofascore.subprocess, "run", fake_run)
    rows = fetch_live_events("tennis")
    assert [row["event_id"] for row in rows] == [11]
```

Write two more tests: a failing custom opener must not invoke `subprocess.run`; a failed curl result must yield `[]`.

- [ ] **Step 2: Run tests and verify RED**

Run `pytest tests/live/test_sofascore.py -q`. Expected: failures because `subprocess` and default `None` opener do not exist yet.

- [ ] **Step 3: Implement the fallback**

In `src/betdash/live/sofascore.py`, import `subprocess`, add `_CurlResponse` and `_curl_opener(url, timeout)`, and add `_load_with_fallback(sport, opener)` that uses the explicit opener as-is or tries `urlopen` then `_curl_opener` when `opener is None`. Change both public fetch defaults to `opener=None` and call `_load_with_fallback`. Preserve current exception tuple and cached fallback logic.

- [ ] **Step 4: Run tests and verify GREEN**

Run scoped tests, then full suite. Expected: scoped green, full suite green.

- [ ] **Step 5: Commit**

`fix(live): fall back to curl for SofaScore live events`
