# Background Worker Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run BetDash collection, training, and outcome backfill continuously without opening the Streamlit dashboard.

**Architecture:** Add a long-lived `Worker` that starts the existing APScheduler-based `Collector` and `Trainer`, plus a small outcome-backfill job. Expose it through CLI/systemd, and disable dashboard-owned workers in the systemd dashboard unit so only one process owns the schedulers.

**Tech Stack:** Python 3.12+, APScheduler, Typer/argparse, systemd user services, pytest.

**Spec:** `docs/superpowers/specs/2026-11-30-background-poll-design.md`

## Global Constraints

- Python >=3.12,<3.15; SQLite remains source of truth.
- No new mandatory dependencies.
- Keep the project local and paper-only; no betting execution or public server.
- systemd units must quote paths containing spaces.
- Only one process may own `Collector`/`Trainer` schedulers when systemd is used.
- Local test command: `pytest -o addopts="" -q -p no:cacheprovider`.

## Review Focus

- Opening the dashboard while the worker runs must not start duplicate schedulers — Task 2 test `test_start_workers_skips_when_disabled`.
- systemd must restart a dead worker without manual intervention — Task 4 unit `Restart=always` assertion; graceful in-process cleanup is covered by Task 1 `Worker.stop()` test.
- Missing optional adapters must not prevent the worker from starting — Task 1 test uses fake collector/trainer and verifies both `start()` calls happen.
 Outcome backfill must run periodically even when no new snapshots arrive — Task 1 test asserts a scheduler job is registered.
- CLI and argparse entrypoints must expose the same commands — Task 3 tests invoke both `app` and `main()`.

---

### Task 1: Worker runtime

**Files:**
- Create: `src/betdash/app/worker.py`
- Modify: `src/betdash/config.py`
- Test: `tests/app/test_worker.py`

**Interfaces:**
- Consumes: `Collector.start()/stop()`, `Trainer.start()/stop()`, `backfill_prediction_outcomes(repo)`.
- Produces: `Worker(settings, repository, collector, trainer, scheduler=None, stop_event=None)` with `start()`, `stop()`, `run()`; module function `run_worker() -> None`.

- [ ] **Step 1: Write the failing test**

```python
def test_worker_starts_and_stops_owned_components(monkeypatch):
    calls = []

    class FakeCollector:
        def start(self):
            calls.append("collector.start")

        def stop(self):
            calls.append("collector.stop")

    class FakeTrainer:
        def start(self):
            calls.append("trainer.start")

        def stop(self):
            calls.append("trainer.stop")

    class FakeScheduler:
        def add_job(self, func, trigger, **kwargs):
            calls.append(("job", trigger, kwargs.get("seconds")))

        def shutdown(self, wait=False):
            calls.append(("shutdown", wait))

    worker = Worker(Settings(), object(), FakeCollector(), FakeTrainer(), FakeScheduler())
    worker.start()
    worker.stop()
    assert calls[:2] == ["collector.start", "trainer.start"]
    assert calls[-1] == ("shutdown", False)
    assert any(c[0] == "job" and c[1] == "interval" for c in calls if isinstance(c, tuple))
```

Also add `test_run_worker_returns_after_stop_event` using fakes and a preset `threading.Event`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/app/test_worker.py`
Expected: FAIL with `ModuleNotFoundError: No module named 'betdash.app.worker'`.

- [ ] **Step 3: Implement `Worker` and `run_worker()`**

Use a `threading.Event` for `run()`, register the backfill job with interval `max(300, settings.poll_seconds * 5)`, and construct real `Repository`, `default_adapters`, `EntityRegistry`, `Collector`, and `Trainer` in `run_worker()`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/app/test_worker.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/app/worker.py src/betdash/config.py tests/app/test_worker.py
git commit -m "feat: add background worker runtime"
```

### Task 2: Prevent duplicate dashboard workers

**Files:**
- Modify: `src/betdash/app/dashboard.py`
- Test: `tests/app/test_dashboard_smoke.py` or new `tests/app/test_dashboard_worker_flag.py`

**Interfaces:**
- Consumes: `Settings.dashboard_workers_enabled`.
- Produces: `StreamlitRuntime.start_workers()` becomes a no-op when the flag is false.

- [ ] **Step 1: Write the failing test**

```python
def test_start_workers_skips_when_disabled():
    runtime = StreamlitRuntime(
        settings=Settings(dashboard_workers_enabled=False),
        repository=object(),
        collector=FakeCollector(),
        trainer=FakeTrainer(),
    )
    runtime.start_workers()
    assert not calls
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/app/test_dashboard_worker_flag.py`
Expected: FAIL because `start_workers()` still calls fake starts.

- [ ] **Step 3: Implement the flag check**

Guard the existing lock-protected body with `if not self.settings.dashboard_workers_enabled: return`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/app/test_dashboard_worker_flag.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/app/dashboard.py src/betdash/config.py tests/app/test_dashboard_worker_flag.py
git commit -m "feat: disable dashboard workers when external worker owns them"
```

### Task 3: CLI entrypoints

**Files:**
- Modify: `src/betdash/app/cli.py`
- Test: `tests/app/test_worker_cli.py`

**Interfaces:**
- Consumes: `run_worker()`, `install_worker()`, `remove_worker()`.
- Produces: Typer command `worker`, argparse flags `--worker`, `--install-worker`, `--remove-worker`.

- [ ] **Step 1: Write the failing tests**

```python
def test_worker_command_runs_worker(monkeypatch):
    called = []
    monkeypatch.setattr(cli, "run_worker", lambda: called.append(True))
    result = CliRunner().invoke(cli.app, ["worker"])
    assert result.exit_code == 0
    assert called == [True]


def test_worker_argparse_flags(monkeypatch):
    called = []
    monkeypatch.setattr(cli, "run_worker", lambda: called.append("run"))
    monkeypatch.setattr(cli, "install_worker", lambda: called.append("install"))
    monkeypatch.setattr(cli, "remove_worker", lambda: called.append("remove"))
    assert cli.main(["--worker"]) == 0
    assert cli.main(["--install-worker"]) == 0
    assert cli.main(["--remove-worker"]) == 0
    assert called == ["run", "install", "remove"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/app/test_worker_cli.py`
Expected: FAIL with missing command/flags.

- [ ] **Step 3: Implement CLI wiring**

Add Typer commands and matching argparse flags; `install-worker`/`remove-worker` print JSON from the service helpers.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/app/test_worker_cli.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/app/cli.py tests/app/test_worker_cli.py
git commit -m "feat: expose worker CLI commands"
```

### Task 4: systemd worker unit

**Files:**
- Modify: `src/betdash/app/service.py`
- Test: `tests/app/test_worker_service.py`

**Interfaces:**
- Consumes: `render_unit()` conventions.
- Produces: `render_worker_unit()`, `install_worker()`, `remove_worker()`; dashboard `render_unit()` includes `Environment=DASHBOARD_WORKERS_ENABLED=0`.

- [ ] **Step 1: Write the failing tests**

```python
def test_worker_unit_quotes_pythonpath_and_uses_worker_mode(monkeypatch, tmp_path):
    root = tmp_path / "Project With Spaces"
    (root / "src/betdash/app").mkdir(parents=True)
    (root / "data/logs").mkdir(parents=True)
    monkeypatch.setattr(service, "_project_root", lambda: root)
    monkeypatch.setattr(service, "_python_exec", lambda: "/opt/py/bin/python")
    monkeypatch.setattr(service, "logs_dir", lambda: root / "data/logs")
    unit = service.render_worker_unit()
    assert f'Environment="PYTHONPATH={root / "src"}"\n' in unit
    assert f'ExecStart="/opt/py/bin/python" -m betdash.app --worker\n' in unit
    assert "Restart=always\n" in unit


def test_dashboard_unit_disables_internal_workers(monkeypatch, tmp_path):
    root = tmp_path / "Project With Spaces"
    (root / "src/betdash/app").mkdir(parents=True)
    monkeypatch.setattr(service, "_project_root", lambda: root)
    monkeypatch.setattr(service, "_python_exec", lambda: "/opt/py/bin/python")
    monkeypatch.setattr(service, "logs_dir", lambda: root / "data/logs")
    assert "Environment=DASHBOARD_WORKERS_ENABLED=0\n" in service.render_unit()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/app/test_worker_service.py`
Expected: FAIL with missing `render_worker_unit` / missing env.

- [ ] **Step 3: Implement service helpers**

Add `WORKER_SERVICE_NAME`, render/install/remove helpers using the existing `_systemctl()` pattern; keep log paths in the worker unit.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest -o addopts="" -q -p no:cacheprovider tests/app/test_worker_service.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/app/service.py tests/app/test_worker_service.py
git commit -m "feat: install dedicated worker systemd unit"
```

### Task 5: Live integration and documentation

**Files:**
- Create: `docs/ops/background-worker.md`
- Modify: `README.md`

**Interfaces:**
- Consumes: all previous tasks.

- [ ] **Step 1: Write the failing check**

```bash
PYTHONPATH=src python3 -m betdash.app --install-worker
systemctl --user is-active betdash-worker.service
```

Expected before implementation: command unknown / unit absent.

- [ ] **Step 2: Run full verification**

Run: `pytest -o addopts="" -q -p no:cacheprovider`
Expected: PASS with full suite green.

- [ ] **Step 3: Install worker and dashboard units in this machine**

Run `--install-worker`, then reinstall the dashboard service so it picks up `DASHBOARD_WORKERS_ENABLED=0`; verify both units are active.

- [ ] **Step 4: Document commands and status**

Write `docs/ops/background-worker.md` and add a short README pointer.

- [ ] **Step 5: Commit**

```bash
git add README.md docs/ops/background-worker.md
git commit -m "docs: describe background worker setup"
```
