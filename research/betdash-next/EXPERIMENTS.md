# Experiment ledger

## EXP-001 — Prequential Elo + regularised logistic regression

**Status:** isolated candidate code and synthetic tests implemented; latest isolated GitHub Actions run on the current branch head passed (Ruff, pytest, CLI help); real-data benchmark not yet run.

**Hypothesis:** stable pre-match rating differences, surface-specific ratings with shrinkage, recent activity/form and rest context may provide a useful probabilistic baseline; an L2 logistic layer may learn corrections without the variance of a high-capacity model.

**Control models:** overall Elo, shrinkage surface Elo. Market baseline is scored only on exact OOF/holdout rows that have valid two-sided pre-match odds.

**Validation:** expanding chronological folds, final untouched chronological holdout, optional embargo, train-only preprocessing, same-UTC-day features computed before any outcomes from that day are applied, paired date-cluster bootstrap for log-loss differences.

**Synthetic smoke:** validates execution and temporal contracts only. It is not evidence that the candidate predicts real tennis better.

**Next:** export a read-only historical database snapshot; inspect identity mapping and coverage manifest; benchmark the candidate against the repository-root model and market on the same eligible observations; investigate differences by ATP/WTA/Challenger/ITF, surface and coverage.


## Engineering checkpoint — 2026-12-19

- Candidate commit before syncing the branch with `main`: `0dbe473a352271ecd1eb921d2447c053eaae60e7`.
- Isolated GitHub Actions workflow: passed (Ruff, pytest, CLI help).
- Coverage includes same-day leakage, multiple same-day Elo updates, chronological OOF/final holdout separation, probability metrics, date-only market prohibition, and read-only SQLite export/name mapping/non-played result exclusion.
- This is software correctness evidence only. No real historical dataset has been evaluated and no predictive-performance improvement is claimed.
- The research branch was subsequently synchronized with `main` via a merge commit; `main` itself was not modified. Current isolated CI status is tracked by the latest branch-head Actions run.


## EXP-002 — Train-only chronological Platt calibration

**Status:** implementation and synthetic regression test pass in isolated GitHub Actions; real-data calibration impact is unknown.

- The base logistic model is fitted on the earlier 80% of unique training dates.
- A Platt logistic calibrator is fitted only on raw probabilities from the later 20% training-date tail, when at least 30 calibration rows and both classes are present.
- If the chronological calibration tail is too small or single-class, the model uses its raw probability and records `identity_fallback`.
- Test/holdout labels are never used to fit the calibrator.
- Raw and calibrated probabilities, plus the calibration method, are preserved in prediction output.
- This design trades some base-model training volume for an honest calibration sample. It must be evaluated against the uncalibrated model on real rolling folds; it is not assumed to improve Brier/log loss.

## EXP-003 — Stateful prequential Elo temporal guard

**Status:** implementation and regression tests committed; latest isolated GitHub Actions run on the current branch head passed.

- A PrequentialElo instance now rejects a transform call whose first UTC day is not strictly later than the last processed UTC day.
- This prevents a caller from splitting one UTC day's matches across multiple calls and accidentally allowing the first chunk's outcomes to affect the second chunk's features.
- It also rejects out-of-order incremental input before mutating player state.
- Batch processing remains unchanged: all matches on a UTC day receive features from the same pre-day state, then their updates are applied together.
- This is a defensive API contract, not evidence of improved forecast quality.

## EXP-004 — Outcome-independent player orientation in SQLite export

**Status:** fix and regression test committed; latest isolated GitHub Actions run on the current branch head passed.

- Root cause: the exporter previously assigned the winner to player slot 1 and the loser to slot 2, while the target was defined as whether player 1 won.
- Consequence: every exported row had target 1. This invalidated all model training and evaluation on exports produced by that implementation.
- Fix: player slots are now assigned by lexicographically sorting canonical participant IDs; winner_id remains the independent outcome field.
- Regression coverage checks a player-2 win and verifies that the parsed target is 0. Existing coverage checks a player-1 win (target 1). The export manifest and experiment report now report both target-class counts so collapsed labels are visible before training.
- Any historical CSV exported before this fix must be discarded and regenerated from a separate read-only snapshot. Existing reports based on such exports must not be used.
- This is a data-contract correction. It does not establish predictive improvement.

## Validation note — prequential holdout state

The final holdout is untouched for model and calibration fitting. Its frozen model is evaluated sequentially: outcomes from a completed earlier UTC-day holdout batch update Elo state for later holdout dates, while no outcome from the current UTC day is available to any match on that day. This estimates a live-updating rating system rather than a static one-shot batch forecast.

## Engineering checkpoint — 2026-12-21

- Target-orientation leakage in the SQLite exporter is fixed: canonical player slots are outcome-independent and target-class counts are included in both export and experiment manifests.
- Additional safeguards: incremental Elo calls reject same-day splits and out-of-order days; offset-aware event dates normalize to UTC; non-played marker matching uses word boundaries; SQLite reads use one read-only transaction and verify the source hash after reading; output/manifest collisions with the database or each other are rejected.
- Isolated CI passed on commit `564e680`: Ruff, 30 pytest tests, and CLI help (Python 3.13).
- The regular repository-root CI workflow is a separate control-project signal and currently fails two root-suite assertions (worker scheduling interval and poll default); these failures do not occur in the isolated candidate workflow. The isolated research workflow is green for the current branch head.
- No real BetDash snapshot has been evaluated. The exporter/ratings/model are not yet evidence of predictive improvement.



## EXP-005 — Export provenance and tournament-key correctness

**Status:** implementation committed to the research sandbox; CI validation pending.

- **Root cause:** the prior export collapsed 27,066 of 27,096 rows to `OTHER`, but emitted no raw league labels in the CSV, making the classification failure impossible to diagnose from the exported artifact. It also copied `event_uid` (a match identifier) into `tournament_id`, creating 27,096 fake one-match tournaments.
- **Change:** preserve `source`, `result_league`, and `canonical_league` as audit-only CSV columns; add raw league-label counts overall and by source to the manifest; leave `tournament_id` empty unless a verified tournament key exists.
- **Hypothesis:** the next export will reveal whether the upstream labels are empty, generic, inconsistent, or contain parseable tour identifiers. This is diagnostic, not a claim that tour coverage has been repaired.
- **Risks:** downstream consumers that assumed tournament_id was populated must handle null/empty values; added audit columns increase CSV width but are not model features.
- **Acceptance:** isolated tests assert provenance fields, raw-label counts, and no fabricated tournament grouping; user re-exports from a separate immutable snapshot and supplies the new CSV/manifest. No main, production DB, or deploy changes.


## EXP-006 — Resolve tour from both result and canonical league labels

**Status:** implementation committed to the research sandbox; CI validation pending.

- **Root cause:** the exporter previously chose results.league with canonical_events.league only as a null fallback. A tournament-name label such as Australian Open therefore masked an explicit canonical tour label such as ATP.
- **Change:** classify using both labels. A single recognised tour across the available labels is accepted; conflicting recognised labels remain OTHER instead of being guessed. Tournament title text is retained for conservative ATP Grand Slam best-of inference.
- **Acceptance:** regression tests cover tournament-name + canonical-tour recovery and explicit source-label conflict. Existing raw labels remain in CSV and manifest for audit.
- **Limitation:** if both stored labels are generic or empty, classification remains unresolved; surface still requires a trusted upstream source.

## 2026-12-23 — ambiguous duplicate event provenance

- **Root cause:** the SQLite exporter previously kept the first row for a repeated `event_uid`; source ordering could silently choose one provider's outcome when another provider disagreed.
- **Hypothesis:** excluding every copy of a repeated event identifier is safer than deterministic-but-arbitrary source precedence until a verified reconciliation key and source-priority policy exist.
- **Alternatives:** select a preferred provider; collapse byte-identical rows; reconcile by participants/date/score. These require explicit provider quality evidence and conflict semantics not currently present in the contract.
- **Risks:** conservative exclusion reduces coverage, including benign duplicate copies; duplicate IDs may represent separate source observations rather than distinct matches.
- **Experiment design:** synthetic SQLite fixture with two sources and opposite winner orientations; assert neither row is exported and both are counted as ambiguous. Re-run isolated BetDash Next CI.
- **Acceptance criteria:** duplicate event IDs never contribute an arbitrary target; source counts remain auditable; read-only snapshot invariant remains intact; full candidate CI passes. No probability improvement is claimed by this data-integrity change.



## EXP-007 — Count raw league provenance before row exclusions

**Status:** implementation and regression test committed; isolated BetDash Next CI passed on 2026-12-23 at commit `9b242723df789a8a70e501d95cbedcd72f205d12` (Ruff, pytest, CLI help).

- **Root cause:** league label counts were incremented only after identity resolution, non-played filtering, and duplicate-event exclusion. The manifest therefore described only rows that survived export filters, despite being presented as raw source-label diagnostics.
- **Change:** count the selected result/canonical league label for every joined source row before any row-level exclusion. Keep exportable-row counts and tour counts separate.
- **Hypothesis:** the manifest will now expose source classification coverage even when records are excluded for ambiguous IDs, missing participants, or non-played results.
- **Risk:** manifest counts will be larger than exported rows and may include records later excluded; consumers must interpret them as raw joined-source diagnostics, not model cohort counts.
- **Acceptance:** a duplicate-event fixture verifies that both excluded source rows remain represented in overall and per-source league-label counts; isolated CI must pass. No forecast-quality claim is made.

## EXP-008 — Conservative semantic reconciliation of duplicate event IDs

**Status:** implemented in the isolated candidate; synthetic regression coverage and isolated GitHub Actions passed on commit `d01c309f7dd4a953cddebe949ceefc7194170498` (Ruff, pytest, CLI help; run 51373304011). Real-snapshot coverage impact remains unmeasured.

- **Root cause:** ADR 0001 quarantined every repeated event UID, including duplicate observations that independently resolve to the same match and outcome. This avoids label contamination but can discard safe cross-provider coverage.
- **Hypothesis:** exact semantic duplicates can be collapsed without introducing source-precedence bias when every row independently resolves to the same date, recognized tour, best-of, canonical participant pair, winner, and non-empty normalized score.
- **Alternatives:** keep quarantining every duplicate; choose a preferred provider; reconcile only by event ID and winner. The latter two are rejected because they can hide identity, score, or competition conflicts.
- **Change:** duplicates are grouped before export. Identical, fully valid semantic rows emit one match with sorted source provenance and a source count. Any invalid copy, unresolved tour, empty score, or signature mismatch quarantines the entire group. Raw provenance counts remain pre-filter; exported source counts count unique accepted matches contributed by each source.
- **Risks:** a reused event ID with identical participant pair, date, score and winner could still represent a different event; this is mitigated by requiring a recognized tour and complete score, but a verified tournament key would strengthen the identity contract. This change does not invent a tournament ID or match start time.
- **Validation:** synthetic fixtures cover safe cross-source duplicates, a valid + invalid copy, differing scores with the same winner, and conflicting winners. Snapshot read-only and source-hash invariants remain required.
- **Acceptance:** no target is selected by source order; ambiguous groups never enter the candidate; safe duplicate groups count once while preserving every contributing source; isolated CI passes. No forecast-quality improvement is claimed until a real snapshot is re-exported and backtested.

## EXP-009 — Explicit insufficient-history status for holdout windows

**Status:** implemented; regression test passed in isolated CI on merge commit `3d5d7810f8bf70f3301a60bc86051774359e5b7b` (run `51375934732`).

- **Root cause:** the CLI defaults to a 180-day final holdout. The owner-provided legacy export spans only 82 calendar dates (2026-09-26 through 2026-12-16), so the requested holdout covers every observation and leaves no training history. The old result only surfaced generic insufficient-data counts, without a top-level reason or the date-span/request details.
- **Hypothesis:** explicit preflight status will prevent empty OOF/holdout metrics from being misread as a model result or an execution failure.
- **Decision:** never auto-shrink a holdout. When its start is on/before the first observed date, return no predictions and status insufficient_dataset_span, including dataset bounds, unique date count and requested split parameters. CLI output now exposes split and holdout status.
- **Alternatives:** silently shorten holdout to fit; silently continue with empty metrics. Both are rejected because they obscure or alter the validation protocol.
- **Validation:** a synthetic 12-date dataset requested with a 30-day holdout must return the explicit status and zero predictions. The legacy 82-day dataset is the real-world triggering example.
- **Risk:** callers must inspect split_info.status; no model or data behavior changes when the requested window is feasible.
- **Acceptance:** lint/tests pass; short history is explicit; no holdout shortening or leakage is introduced. This is an evaluation reliability fix, not a forecast-accuracy improvement.


## EXP-010 — Regularized time-tail Platt calibration

**Status:** candidate implemented in the isolated branch; unit regression added; this ablation is exploratory and requires a fresh untouched future holdout.

- **Root cause:** the current Platt calibrator used \`LogisticRegression(C=1e6)\`, effectively an unregularized fit on the last 20% of each training fold. On the legacy export, the first OOF fold had only 253 training matches and a small calibration tail; the fit became unstable (fold Log Loss 0.9783, calibration slope 0.135 overall).
- **Dataset fingerprint:** CSV SHA-256 \`14f8dc43bccf9e63c8a6426548f39707f0e6c6e3b7db98f006ff7121e3fd0ace\`; source snapshot SHA-256 \`e5211ce0d99d4dc18f8ff80a604d4c512c571e0e4cbdd45bfd228dd36721a6bd\`; legacy manifest schema 1.0; 27,096 matches; 82 dates; 2026-09-26 to 2026-12-16.
- **Data limitations:** 27,066/27,096 rows are tour OTHER; ATP 15, WTA 15, Challenger 0, ITF 0. Surface is unknown for all rows. No odds were included. All 27,096 tournament_id values equal match_id and therefore are not usable tournament identifiers. All participant IDs are name-based. This sample cannot support reliable tour/surface/market segmentation.
- **Design:** expanding prequential features; 5 OOF folds, 60 OOF dates, n=22,840; min_train=250, test_days=14, holdout_days=14, embargo=0, logistic C=0.1, seed=17. Date-cluster paired bootstrap, 1,000 draws. Calibration was fit only on each fold's chronological training tail. The previously inspected 14-day final holdout is marked consumed and was not used to select this calibration setting.
- **OOF comparison (all models on the same 22,840 predictions):**

| Model | Log Loss | Brier | ECE | AUC | Accuracy | Calibration intercept / slope |
|---|---:|---:|---:|---:|---:|---:|
| Elo | 0.68251 | 0.24475 | 0.02626 | 0.58527 | 0.55836 | -0.0076 / 1.7622 |
| Logistic, raw | 0.68444 | 0.24571 | 0.03101 | 0.57941 | 0.55499 | -0.1012 / 0.8185 |
| Platt C=1e6 | 0.74451 | 0.25629 | 0.04218 | 0.58208 | 0.56156 | +0.0165 / 0.1354 |
| Platt C=1.0 | 0.67911 | 0.24311 | 0.00805 | 0.58729 | 0.55714 | -0.0148 / 0.9315 |

- **Paired date-cluster uncertainty:** C=1.0 vs raw logistic mean Log Loss difference -0.00533, 95% interval [-0.00754, -0.00325]; C=1.0 vs Elo -0.00339, interval [-0.00757, +0.00071] (includes zero). Raw logistic vs Elo +0.00193, interval [-0.00322, +0.00706]. Thus regularized calibration clearly improves on the raw logistic candidate in this diagnostic, but it is not proven better than Elo.
- **Fold stability:** calibrated Log Loss was 0.69777, 0.69197, 0.68127, 0.65161 and 0.63617 across folds 1–5; Elo was 0.69400, 0.68515, 0.68189, 0.67045 and 0.66990. The candidate still loses to Elo on the first two folds and the aggregate difference vs Elo is statistically uncertain.
- **Alternatives tested:** C=0.1 produced OOF Log Loss 0.67889 and slope 1.061; C=1.0 was selected as the less aggressive departure from a conventional regularized fit. Raising the minimum calibration sample threshold to 250 did not improve the result (Log Loss 0.68303), suggesting regularization, not merely skipping early calibration, was the important change.
- **Implementation:** calibrator C is now a named constant \`PLATT_REGULARIZATION_C=1.0\`; the synthetic test verifies the time-tail calibration path uses the regularized estimator and emits finite probabilities.
- **Reproducibility caveat:** the numeric ablation above was produced by an isolated exploratory reproduction of the reviewed feature/walk-forward logic against the legacy export, not by the committed CLI runner. It is diagnostic evidence, not an official benchmark artifact. The code change and regression test still require isolated CI. Re-run the official pipeline against a fresh schema-1.2 export before any model conclusion.
- **Acceptance:** current isolated CI passes; on a fresh snapshot the official runner must reproduce stable calibration across multiple rolling folds and a new independent holdout. Candidate promotion requires probability metrics vs Elo and production with paired uncertainty; no CLV or market claim is possible from this dataset.
