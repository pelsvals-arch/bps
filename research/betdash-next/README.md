# BetDash Next — isolated research workspace

This directory is an independent development area for evaluating substantial changes to BetDash.

## Non-negotiable isolation

- The existing application at the repository root is the **control/baseline**. Do not edit or move its files while developing a candidate here.
- Candidate code, dependencies, tests, configurations and experiment notes belong under this directory.
- Do not import the production application as an implicit dependency. Any reused logic must be copied/adapted deliberately and covered by parity tests.
- Never point experiments at the live SQLite database. Use an immutable, documented snapshot or a separately generated dataset. Keep private/raw data and model artifacts out of Git.
- Do not merge candidate code into the application root until the validation protocol passes and the user has reviewed the evidence.

## Intended layout

- `src/betdash_next/` — candidate implementation (data contracts, features, ratings/models, calibration, prediction).
- `tests/` — unit, integration, leakage, temporal-split and regression tests.
- `experiments/` — versioned experiment definitions and concise result summaries (no raw personal data).
- `data/` — local-only datasets or pointers/instructions; never commit production databases.
- `artifacts/` — local-only model outputs, folds and reports; never commit large/private artifacts.
- `docs/` — architecture decisions, assumptions and migration notes.

## Development rule

Prefer the strongest experimentally supported design, even when it requires replacing core architecture or model choices. Keep each experiment reproducible: commit hash, dataset fingerprint, feature version, time window, split definition, random seeds, model configuration and metrics must be recorded.

A model or refactor is not an improvement merely because tests pass or in-sample metrics improve. It must beat strong baselines on identical, leakage-safe out-of-sample observations with uncertainty reported.
