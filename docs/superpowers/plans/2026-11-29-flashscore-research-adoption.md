# Flashscore Research Adoption Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make consensus benchmark probabilities robust to one outlier bookmaker and record which parts of the four reviewed Flashscore repositories were deliberately not adopted.

**Architecture:** Change only `consensus_prob` from mean to median over per-bookmaker de-vigged probabilities, leaving grouping, coverage and all other behavior untouched. Add one docs note that records the four repositories and the adoption decision. No new dependencies, no network code, no schema changes.

**Tech Stack:** Python 3.12, stdlib `statistics.median`, pytest.

**Spec:** `docs/superpowers/specs/2026-11-29-flashscore-research-adoption-design.md`

## Global Constraints

- Python >=3.12,<3.13.
- No new runtime dependencies.
- Do not modify `odds_snapshots`, closing lines, CLV, SofaScore live or `models/features.py`.
- Preserve `Snapshot` grouping by `(market, line)`, latest-snapshot-per-outcome selection, requirement of at least two outcomes per bookmaker, coverage >= 2 rule, and `(0.0, coverage)` fallback.
- Existing two-book tests expect `0.525` from probabilities `0.5` and `0.55`; median must keep that value.

## Review Focus

- One bookmaker quotes an extreme price (e.g. de-vigged 0.9 among 0.5 and 0.55): median must be 0.55, not the mean 0.65 — covered by `test_consensus_uses_median_when_one_book_is_outlier`.
- Coverage stays honest: with a single qualifying book, result remains `(0.0, 1)` — covered by existing `test_consensus_returns_zero_when_coverage_below_two`.
- Existing two-book behavior and market/line isolation stay unchanged — covered by existing `test_consensus_de_vigs_each_book_then_averages`, `test_consensus_isolates_markets_and_lines`, `test_consensus_ignores_shared_outcome_labels_in_other_markets`.
- No new network calls or dependencies — verified by reading the final diff.
- The decision note names all four repositories and states why Apify / curl_cffi / x-fsign were rejected — verified by grep in Task 2.

---

### Task 1: Median-based consensus probability

**Files:**
- Modify: `src/betdash/markets/consensus.py:1-62`
- Test: `tests/markets/test_consensus.py`

**Interfaces:**
- Consumes: `Snapshot` from `betdash.db.repository`, `implied_probs` from `betdash.markets.de_vig`.
- Produces: unchanged `consensus_prob(snapshots: list[Snapshot], outcome: str) -> tuple[float, int]`.

- [ ] **Step 1: Write the failing test**

Add to `tests/markets/test_consensus.py`:

```python
def test_consensus_uses_median_when_one_book_is_outlier():
    snaps = [
        make_snapshot("a", "p1", 2.0),
        make_snapshot("a", "p2", 2.0),      # fair p1 = 0.5
        make_snapshot("b", "p1", 1.8),  # fair p1 = 0.55
        make_snapshot("b", "p2", 2.2),
        make_snapshot("c", "p1", 1.11111),  # outlier: fair p1 ~= 0.9
        make_snapshot("c", "p2", 10.0),
    ]
    prob, coverage = consensus_prob(snaps, "p1")
    assert coverage == 3
    assert abs(prob - 0.55) < 1e-4
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/markets/test_consensus.py::test_consensus_uses_median_when_one_book_is_outlier -v`
Expected: FAIL with `assert abs(prob - 0.55) < 0.0001` (mean gives about 0.65).

- [ ] **Step 3: Implement median aggregation**

In `src/betdash/markets/consensus.py`, import `median` from `statistics` and replace the mean expression at line 62 with `median(probs)`. Leave every other line unchanged. Update the module docstring and function docstring to say the benchmark is the median of per-bookmaker de-vigged probabilities.

- [ ] **Step 4: Run consensus tests**

Run: `pytest tests/markets/test_consensus.py -v`
Expected: PASS, including all pre-existing tests.

- [ ] **Step 5: Commit**

```bash
git add src/betdash/markets/consensus.py tests/markets/test_consensus.py
git commit -m "fix: use median for consensus benchmark probabilities"
```

### Task 2: Record the research decision

**Files:**
- Create: `docs/flashscore-repositories-2026-11-29.md`

**Interfaces:**
- Consumes: nothing.
- Produces: a human-readable note referenced from future research.

- [ ] **Step 1: Write the note**

Create `docs/flashscore-repositories-2026-11-29.md` with four sections, one per repository, naming the exact GitHub URL and stating:
  - omkarcloud/flashscore-scraper: self-hosted MIT Python service; only source reused was the median-consensus idea; `x-fsign`, curl_cffi, bottle and marshmallow rejected.
  - minmaxerdev/flashscore-scraper-api: Apify Actor with docs/schema only; median no-vig consensus adopted, paid API not.
  - clearfetch/flashscore-tennis-scraper: Apify Actor, tennis details but no odds; H2H/surface/rank features already exist locally, so nothing adopted.
  - structlabs-hq/flashscore-tennis-stats-api-n8n-mcp: n8n/MCP config for a paid Apify Actor; nothing adopted.

- [ ] **Step 2: Verify content**

Run: `grep -c 'github.com/' docs/flashscore-repositories-2026-11-29.md`
Expected: `4`.
Run: `grep -c 'Apify' docs/flashscore-repositories-2026-11-29.md`
Expected: at least `3`.

- [ ] **Step 3: Commit**

```bash
git add docs/flashscore-repositories-2026-11-29.md
git commit -m "docs: record Flashscore repository adoption decision"
```

## Final verification

- `pytest` — full suite passes.
- `git diff --check` — no whitespace errors.
- `git status --short` — clean.
