# Release notes accuracy design

**Goal:** make `docs/RELEASE-1.0.md` describe the current local state truthfully after the post-release improvements.

## Why

The release notes say "`impl` branch and annotated tag `v1.0` point to a single root commit". That was true at release time, but `master` and `impl` now contain nine local commits after `4791dc2`, while the tag still marks the frozen release. A reader checking the docs against git sees a false statement. The same notes also omit Backtest Lab from the dashboard scope even though it is now a real screen.

## Approaches

1. **Keep the notes purely historical.** Rejected: the sentence about branches is written in the present tense and is now wrong.
2. **Rewrite the History and Scope sections in place, and add a small test that guards the key claims.** Chosen: one file to read, one test that catches a future stale rewrite, no new process.
3. **Create a separate CHANGELOG.** Rejected: more files for a small correction; the existing release note is where readers already look.

## Decisions

- Keep `v1.0` annotated at `4791dc2`; do not move the tag or bump the version.
- State that post-release work lives locally on `master` and `impl`, and has not been pushed.
- Name the three post-release areas: score-engine wiring, settled-prediction metrics, Backtest Lab presentation.
- Add Backtest Lab to the dashboard scope bullet.
- Guard the text with a test in `tests/test_project_metadata.py`.

## Constraints

- Work in `.worktrees/impl` on branch `impl`; do not amend earlier commits.
- Python `>=3.12,<3.13`; full pytest suite must stay green.
- TDD: failing test before the documentation edit.
- No schema, adapter, `FEATURES_VERSION`, dependency, metric or GitHub changes.
- Commit with contextual-commits action lines.

## Non-goals

- No remote update, push, or PR.
- No version bump or tag movement.
- No general documentation restructure.
