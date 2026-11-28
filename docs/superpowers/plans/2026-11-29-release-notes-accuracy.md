# Release Notes Accuracy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** correct stale branch/tag and scope claims in `docs/RELEASE-1.0.md` and guard them with a test.

**Architecture:** One documentation edit plus one metadata test. The test reads the release notes from disk and asserts the precise claims that must remain true; no runtime code changes.

**Tech Stack:** Python 3.12, pytest.

**Spec:** `docs/superpowers/specs/2026-11-29-release-notes-accuracy-design.md`

## Global Constraints

- Work in `.worktrees/impl` on branch `impl`; do not amend earlier commits.
- Python `>=3.12,<3.13`; full pytest suite must stay green.
- TDD: failing test before implementation for every task.
- No schema, adapter, `FEATURES_VERSION`, dependency, metric or GitHub changes.
- Commit with contextual-commits action lines.

## Review Focus

- The present-tense claim that `impl` and the tag point to one commit must be gone — Task 1 test `test_release_notes_describe_post_release_state`.
- The tag must still be described as frozen at `4791dc2` — Task 1 test `test_release_notes_describe_post_release_state`.
- Post-release work must be described as local on `master` and `impl`, not pushed — Task 1 test `test_release_notes_describe_post_release_state`.
- Backtest Lab must appear in the dashboard scope — Task 1 test `test_release_notes_describe_post_release_state`.
- No runtime behavior, version, tag or remote state may change — verified by the full suite and `git rev-parse v1.0`.

---

### Task 1: Correct release notes

**Files:**
- Modify: `docs/RELEASE-1.0.md`
- Test: `tests/test_project_metadata.py`

**Interfaces:**
- Consumes: repository file `docs/RELEASE-1.0.md`.
- Produces: no runtime interface; only documented claims.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_project_metadata.py`:

```python
def test_release_notes_describe_post_release_state():
    text = Path("docs/RELEASE-1.0.md").read_text()

    assert "point to a single root commit" not in text
    assert "annotated tag `v1.0` still points to `4791dc2`" in text
    assert "Local work after the release lives on `master` and `impl`" in text
    assert "Backtest Lab" in text
```

- [ ] **Step 2: Run test to verify it fails**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/test_project_metadata.py::test_release_notes_describe_post_release_state -q`
Expected: FAIL on the stale text assertions before the docs edit.

- [ ] **Step 3: Update the release notes**

Modify `docs/RELEASE-1.0.md`:
- Add `Backtest Lab` to the dashboard scope bullet.
- Replace the History sentence that says the `impl` branch and annotated tag point to a single root commit with: the tag still points to `4791dc2`, local work after the release lives on `master` and `impl` and has not been pushed, and the three post-release areas are score-engine wiring, settled-prediction metrics, and Backtest Lab presentation.

Keep the archive, bundle, data terms and running instructions unchanged.

- [ ] **Step 4: Run tests to verify they pass**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest -q`
Expected: 470 passed.

Also run: `git rev-parse 'v1.0^{commit}'`
Expected: `4791dc2...` unchanged.

- [ ] **Step 5: Commit**

```bash
git add docs/RELEASE-1.0.md tests/test_project_metadata.py
git commit -m "docs: correct post-release history claims" -m "intent(release): keep release notes true after local improvements" -m "decision(release): freeze tag v1.0 at 4791dc2 and describe master/impl as local post-release work" -m "constraint(release): no remote or tag changes" -m "learned(release): a present-tense branch claim goes stale as soon as work continues"
```
