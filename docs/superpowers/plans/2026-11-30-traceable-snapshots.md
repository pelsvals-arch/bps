# Traceable Snapshots Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make odds snapshots traceable and honestly reported in BetDash without changing its local, personal, tennis-only scope.

**Architecture:** Extend the existing append-only SQLite snapshot table with provenance/correction metadata, align the collector's in-memory dedup key with the database UNIQUE key, add a read-only replay report, tighten point-in-time/embargo checks in training, add bounded reconnect/backoff and snapshot-generation semantics to the Winline adapter, and surface age/version in the dashboard with two short runbooks.

**Tech Stack:** Python 3.12+, stdlib `sqlite3`, existing `pydantic-settings`, `pytest`, Streamlit, `websockets.sync.client`. No new runtime dependencies.

**Spec:** `docs/superpowers/specs/2026-11-30-traceable-snapshots-design.md`

## Global Constraints

- SQLite remains the single source of truth; `odds_snapshots` stays append-only — never UPDATE or DELETE historical rows.
- Existing databases must keep working: new columns are added with NULL defaults; old rows read as `None`.
- No new runtime dependencies. No betting, no public server, no account automation.
- The database UNIQUE key is and remains `(event_uid, bookmaker, market, outcome, line_key, observed_at, adapter_version)`; `line_key` uses `-1e308` for `line IS NULL`.
- Freshness threshold in the dashboard is `900` seconds; Trainer embargo default is `5` minutes, matching `BacktestEngine`.
- Every change is covered by a test and ends with a commit.

## Review Focus

1. **Legacy database without new columns** — opening it must add columns with NULL defaults and preserve every old row. Test: Task 1 Step 1.
2. **`line=None` versus numeric `line`** — collector dedup must use the same `-1e308` sentinel as the DB so equivalent snapshots do not produce conflicting inserts. Test: Task 2 Step 1.
3. **Correction row** — must be appended with `supersedes`, leave the original untouched, and be counted by the read-only replay report. Test: Task 3 Step 1.
4. **Late result and near-boundary training row** — `build_features(..., as_of=t)` must not see a result dated after `t`; Trainer walk-forward must exclude rows inside the 5-minute embargo. Test: Task 4 Step 1.
5. **Dashboard row with missing metadata** — `freshness_sec=None` or unknown version must render explicit badges instead of raising. Test: Task 6 Step 1.
6. **Tiny calibration segment** — a one-match league must show its denominator and the data/model version instead of a dramatic metric with no context. Test: Task 7 Step 1.

---

### Task 1: Snapshot traceability columns and repository roundtrip

**Files:**
- Modify: `src/betdash/db/schema.sql`
- Modify: `src/betdash/db/repository.py`
- Test: `tests/db/test_snapshot_traceability.py` (new)

**Interfaces:**
- Consumes: `init_db`, `Repository.connection`, existing `Snapshot`.
- Produces: `Snapshot` gains optional fields `payload_hash: str | None = None`, `market_version: str | None = None`, `correction_type: str | None = None`, `supersedes: int | None = None`, `run_id: str | None = None`; `save_snapshots` persists them; `_ensure_odds_snapshot_columns` migrates legacy databases.

- [ ] **Step 1: Write the failing test**

Create `tests/db/test_snapshot_traceability.py` with two tests:

```python
def test_legacy_database_is_migrated_without_losing_rows(tmp_path):
    # create odds_snapshots with the pre-change columns only, insert one row,
    # open Repository(path), assert PRAGMA table_info contains the five new
    # columns and the original row is still present with NULL new values.

def test_snapshot_traceability_fields_roundtrip(tmp_path):
    repo = Repository(tmp_path / "betdash.sqlite")
    row = Snapshot(
        event_uid="e1", bookmaker="Pari", market="m", outcome="p1",
        odds_decimal=2.0, observed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        source_event_id="src-1", adapter_version="v1",
        payload_hash="abc", market_version="v1",
        correction_type=None, supersedes=None, run_id="run-1",
    )
    assert repo.save_snapshots([row]) == 1
    loaded = repo.last_snapshots("e1")[0]
    assert loaded.payload_hash == "abc"
    assert loaded.market_version == "v1"
    assert loaded.correction_type is None
    assert loaded.supersedes is None
    assert loaded.run_id == "run-1"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/db/test_snapshot_traceability.py -v`
Expected: FAIL on missing columns / missing `Snapshot` fields.

- [ ] **Step 3: Implement schema and repository changes**

In `schema.sql` add the five columns to `odds_snapshots` with no NOT NULL constraint. In `_ensure_odds_snapshot_columns`, add any missing column using `ALTER TABLE ... ADD COLUMN` after checking `PRAGMA table_info`. Extend `Snapshot`, `_INSERT_SNAPSHOT`, `save_snapshots`, and `_snapshot_from_row` so the five fields are written and read. Keep the existing 12-arg insert compatible by appending the five new params.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/db/test_snapshot_traceability.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/db/schema.sql src/betdash/db/repository.py tests/db/test_snapshot_traceability.py
git commit -m "feat: add traceability fields to odds snapshots"
```

---

### Task 2: Collector dedup key alignment and per-row provenance

**Files:**
- Modify: `src/betdash/ingest/collector.py`
- Test: `tests/ingest/test_collector_dedup.py` (new)

**Interfaces:**
- Consumes: `Snapshot` with fields from Task 1; `RawOdd`; `Collector._payload_hash`.
- Produces: `Collector.poll_once(run_id: str | None = None) -> int` (default generated `uuid4().hex`), `_dedupe_snapshots` key `(event_uid, bookmaker, market, outcome, float(line) if line is not None else -1e308, observed_at, source_event_id, adapter_version)`, and `_normalize_fetched` sets `payload_hash=_payload_hash([raw])`, `market_version=adapter_version`, `run_id`.

- [ ] **Step 1: Write the failing test**

```python
def test_dedupe_uses_database_line_sentinel():
    a = Snapshot(event_uid="e", bookmaker="B", market="m", outcome="p1",
                 line=None, odds_decimal=2.0, observed_at=T,
                 source_event_id="s", adapter_version="v1")
    b = replace(a, line=-1e308)
    assert Collector._dedupe_snapshots([a, b]) == [a]

def test_poll_once_attaches_run_id_and_payload_hash(monkeypatch):
    # stub adapter returns one RawOdd; call Collector.poll_once(run_id="run-x")
    # assert saved/returned Snapshot has run_id == "run-x" and non-empty payload_hash
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/ingest/test_collector_dedup.py -v`
Expected: FAIL on dedup key and missing fields.

- [ ] **Step 3: Implement collector changes**

Add optional `run_id` to `poll_once` and `_poll_once_locked`, generating one per poll when omitted. In `_normalize_fetched`, set the three provenance fields above. Replace the `str(line)` dedup component with the DB sentinel expression. Keep `_payload_hash` as-is; call it with a single-element list per row.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/ingest/test_collector_dedup.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/ingest/collector.py tests/ingest/test_collector_dedup.py
git commit -m "feat: align collector dedup with snapshot schema"
```

---

### Task 3: Append-only correction recording and read-only replay report

**Files:**
- Create: `src/betdash/backtest/replay.py`
- Modify: `src/betdash/db/repository.py`
- Test: `tests/backtest/test_replay.py` (new)

**Interfaces:**
- Consumes: `Repository`, `Snapshot` from Task 1.
- Produces: `Repository.record_correction(snapshot: Snapshot, supersedes_id: int) -> int`; `replay_report(repository: Repository, event_uid: str | None = None) -> dict[str, int | list[int]]` with keys `rows`, `corrections`, `unmatched_supersedes`, `payload_hash_conflicts`. The function performs no writes.

- [ ] **Step 1: Write the failing test**

```python
def test_correction_is_appended_and_reported(tmp_path):
    repo = Repository(tmp_path / "betdash.sqlite")
    original = Snapshot(
        event_uid="e",
        bookmaker="B",
        market="m",
        outcome="p1",
        odds_decimal=2.0,
        observed_at=T,
        source_event_id="s",
        adapter_version="v1",
        payload_hash="old",
    )
    repo.save_snapshots([original])
    original_id = repo.snapshot_history("e")[0]["id"]
    corrected = replace(original, odds_decimal=2.1, payload_hash="new")
    assert repo.record_correction(corrected, original_id) > original_id
    rows = repo.snapshot_history("e")
    assert len(rows) == 2 and rows[0]["id"] == original_id
    assert rows[-1]["supersedes"] == original_id
    report = replay_report(repo, "e")
    assert report["rows"] == 2
    assert report["corrections"] == 1
    assert report["unmatched_supersedes"] == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/backtest/test_replay.py -v`
Expected: FAIL because `record_correction`/`replay_report` do not exist.

- [ ] **Step 3: Implement correction recording and replay report**

`record_correction` sets `correction_type="provider"` when unset, sets `supersedes`, inserts through the same append-only SQL path, returns `lastrowid`. `replay_report` reads rows via `snapshot_history`/SQL, counts rows with non-NULL `supersedes`, lists ids whose `supersedes` is not present in the result set, and lists ids whose `payload_hash` differs from the row they supersede. No `UPDATE`/`DELETE`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/backtest/test_replay.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/backtest/replay.py src/betdash/db/repository.py tests/backtest/test_replay.py
git commit -m "feat: add append-only corrections and replay report"
```

---

### Task 4: Point-in-time feature guard and Trainer embargo alignment

**Files:**
- Modify: `src/betdash/models/trainer_helpers.py`
- Modify: `src/betdash/models/trainer.py`
- Test: `tests/models/test_point_in_time.py` (new)

**Interfaces:**
- Consumes: `build_features`, existing `Trainer._row_time`.
- Produces: `walk_forward_windows(rows: Sequence[dict], window: int, embargo: timedelta, row_time: Callable[[dict], datetime]) -> Iterator[tuple[list[dict], list[dict]]]` in `trainer_helpers.py`; `Trainer.__init__(..., embargo: timedelta = timedelta(minutes=5))` and `_walk_forward_oof_rows` uses the helper.

- [ ] **Step 1: Write the failing test**

```python
def test_walk_forward_windows_respect_embargo():
    rows = [{"event_start_at": T, "y": 0},
            {"event_start_at": T + timedelta(minutes=1), "y": 1},
            {"event_start_at": T + timedelta(minutes=10), "y": 0}]
    windows = list(walk_forward_windows(rows, window=1,
                   embargo=timedelta(minutes=5),
                   row_time=lambda r: r["event_start_at"]))
    second_train, second_test = windows[1]
    assert rows[1] not in second_train  # inside embargo
    assert second_test == [rows[2]]

def test_build_features_ignores_result_after_as_of(tmp_path):
    # insert snapshot before as_of and a result row after as_of;
    # assert build_features(event, repo, as_of=t) does not include that result
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/models/test_point_in_time.py -v`
Expected: FAIL on missing `walk_forward_windows` / embargo behavior.

- [ ] **Step 3: Implement helper and wire Trainer**

Add the pure helper: for each test window starting at index `i`, `train = [r for r in rows[:i] if row_time(r) <= row_time(test_rows[0]) - embargo]`, `test = rows[i:i + window]`. In `Trainer`, add the optional `embargo` constructor argument and replace the inline split in `_walk_forward_oof_rows` with the helper using the existing `_row_time` logic. Leave `BacktestEngine` unchanged.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/models/test_point_in_time.py tests/tennis/test_oof_performance.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/models/trainer_helpers.py src/betdash/models/trainer.py tests/models/test_point_in_time.py
git commit -m "feat: align OOF embargo and pin point-in-time features"
```

---

### Task 5: Winline bounded reconnect backoff and snapshot generation

**Files:**
- Modify: `src/betdash/adapters/winline.py`
- Test: `tests/adapters/test_winline_reconnect.py` (new)

**Interfaces:**
- Consumes: existing `fetch_snapshot`, `_mark_success`, `_mark_failure`, `AdapterHealth`.
- Produces: module-level `reconnect_delay(error_count: int, base: float = 1.0, cap: float = 60.0) -> float` returning `min(cap, base * 2 ** max(0, error_count - 1))`; `WinlineAdapter.snapshot_generation: int` incrementing on each successful `fetch_snapshot`.

- [ ] **Step 1: Write the failing test**

```python
def test_reconnect_delay_is_bounded():
    assert reconnect_delay(0) == 1.0
    assert reconnect_delay(3) == 4.0
    assert reconnect_delay(20) == 60.0

def test_snapshot_generation_increments_only_on_success(monkeypatch):
    # stub _connect_ws/recv to succeed once then fail; assert generation == 1
    # and a failure does not increment it
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/adapters/test_winline_reconnect.py -v`
Expected: FAIL on missing symbols.

- [ ] **Step 3: Implement bounded backoff and generation counter**

Add the pure `reconnect_delay` helper. In `fetch_snapshot`, on connection/read failure compute the delay from current `error_count`, log it with `logging.getLogger(__name__)`, and pass it to a single retry via module-level `time.sleep` capped at 5 seconds; do not let it grow without bound. Increment `snapshot_generation` only after a successful, deduplicated snapshot is returned. A fresh websocket connection per call remains the authoritative snapshot; no delta replay is attempted.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/adapters/test_winline_reconnect.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/adapters/winline.py tests/adapters/test_winline_reconnect.py
git commit -m "feat: add bounded winline reconnect backoff"
```

---

### Task 6: Dashboard state badges and operational runbooks

**Files:**
- Modify: `src/betdash/app/dashboard_helpers.py`
- Modify: `src/betdash/app/dashboard.py`
- Create: `docs/runbooks/stale-odds.md`
- Create: `docs/runbooks/replay.md`
- Test: `tests/app/test_dashboard_state_badges.py` (new)

**Interfaces:**
- Consumes: rows from `Repository.status()` / `adapter_status()`.
- Produces: `snapshot_state_badges(freshness_sec: float | None, version: str | None = None, correction_count: int = 0, model_version: str | None = None) -> list[str]` in `dashboard_helpers.py`, used by `_render_data_health`.

- [ ] **Step 1: Write the failing test**

```python
def test_snapshot_state_badges_handles_missing_metadata():
    assert snapshot_state_badges(None) == ["нет данных", "версия неизвестна"]


def test_snapshot_state_badges_marks_stale_and_corrections():
    badges = snapshot_state_badges(1200, "v3", 2)
    assert badges == ["устарело", "версия v3", "правок: 2"]


def test_snapshot_state_badges_shows_model_version():
    badges = snapshot_state_badges(1200, "v3", 2, "m4")
    assert badges == ["устарело", "версия v3", "правок: 2", "модель m4"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/app/test_dashboard_state_badges.py -v`
Expected: FAIL on missing helper.

- [ ] **Step 3: Implement badges and docs**

Add the pure helper: `freshness_sec is None` → `["нет данных"]`; `> 900` → `["устарело"]`; otherwise `["актуально"]`; append `["версия неизвестна"]` or `["версия <v>"]`; append `["правок: <n>"]` when `correction_count`, and append `["модель <m>"]` when `model_version` is supplied. In `_render_data_health`, add a `state_badges` column using these values alongside the existing 900-second warning. Write `docs/runbooks/stale-odds.md` and `docs/runbooks/replay.md` with short sections: symptom, detection signal, safe action, reconciliation, exit criteria — using the structure from the site articles, without adding product features.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/app/test_dashboard_state_badges.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/app/dashboard_helpers.py src/betdash/app/dashboard.py docs/runbooks/stale-odds.md docs/runbooks/replay.md tests/app/test_dashboard_state_badges.py
git commit -m "feat: show snapshot state badges and add runbooks"
```

---

### Task 7: Segment calibration with denominators

**Files:**
- Modify: `src/betdash/tennis/evaluation.py`
- Test: `tests/tennis/test_segment_calibration.py` (new)

**Interfaces:**
- Consumes: `EvaluationPair` and `evaluation_report(pairs) -> dict[str, Any]` from `evaluation.py`.
- Produces: `segment_calibration_report(pairs: Sequence[EvaluationPair], segment_key: str, data_version: str | None = None, model_version: str | None = None) -> dict[str, dict[str, Any]]`; every segment value contains `denominator`, `result_brier`, `result_log_loss`, `data_version`, and `model_version`.

- [ ] **Step 1: Write the failing test**

```python
def test_segment_calibration_reports_denominator_and_versions():
    pairs = [
        {
            "league": "ATP",
            "observed_at": "2026-01-01T00:00:00Z",
            "actual": 1.0,
            "distribution": {((1, 0),): 0.7, ((0, 1),): 0.3},
        },
        {
            "league": "ATP",
            "observed_at": "2026-01-02T00:00:00Z",
            "actual": 0.0,
            "distribution": {((1, 0),): 0.7, ((0, 1),): 0.3},
        },
        {
            "league": "WTA",
            "observed_at": "2026-01-03T00:00:00Z",
            "actual": 1.0,
            "distribution": {((1, 0),): 0.9, ((0, 1),): 0.1},
        },
    ]
    report = segment_calibration_report(pairs, "league", "data-v1", "model-m1")
    assert report["ATP"]["denominator"] == 2
    assert report["WTA"]["denominator"] == 1
    assert report["ATP"]["data_version"] == "data-v1"
    assert report["ATP"]["model_version"] == "model-m1"
    assert round(report["ATP"]["result_brier"], 2) == 0.29
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/tennis/test_segment_calibration.py -v`
Expected: FAIL on missing `segment_calibration_report`.

- [ ] **Step 3: Implement `segment_calibration_report` in `src/betdash/tennis/evaluation.py`**

Group pairs by `str(pair.get(segment_key, "неизвестно"))`; for each group call `evaluation_report(group)` and add `denominator=len(group)`, `data_version`, and `model_version`. Keep the function pure and reuse the existing report rather than recomputing metrics.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/tennis/test_segment_calibration.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/tennis/evaluation.py tests/tennis/test_segment_calibration.py
git commit -m "feat: add segment calibration report with denominators"
```

---

### Self-review (before handoff)

- [ ] Every spec goal has a task: dedup/schema (1,2), corrections/replay (3), age/version UI (6), point-in-time + embargo (4), reconnect/backoff (5), runbooks (6), segment calibration with denominators (7).
- [ ] No task writes to or deletes existing snapshot rows; append-only constraint is explicit in Tasks 1 and 3.
- [ ] Type/name consistency: `Snapshot` fields are identical in Tasks 1–3; `replay_report` keys are identical in Task 3 interfaces and test; `walk_forward_windows` signature is identical in Task 4; `reconnect_delay` and `snapshot_generation` identical in Task 5; `snapshot_state_badges` identical in Task 6; `segment_calibration_report` identical in Task 7 interfaces and test.
- [ ] Review Focus has six lines and each is pinned to a concrete failing test in the owning task.
- [ ] No new runtime dependency; no betting/public-server feature; plan length is proportionate to the design.
