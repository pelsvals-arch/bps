# ADR 0002 — Glicko-2 period update primitive

- **Status:** accepted for research-only implementation; integration into candidate evaluation is pending.
- **Context:** Elo provides a useful baseline but does not represent uncertainty in player ratings. Glicko-2 offers rating deviation and volatility, but its results depend on explicit rating-period semantics.
- **Decision:** add a pure single-player period-update primitive. The caller must supply complete period observations and opponent pre-period snapshots. Do not infer match grouping or update ratings between matches in the same period.
- **Alternatives:** retain Elo only (simpler but no uncertainty); implement ad-hoc RD decay (not standard Glicko-2); add a third-party package (less transparent and harder to audit).
- **Risks:** period length is a modelling choice; applying match-by-match updates within a day leaks same-period information. The primitive is not yet a full prequential model and must not be used for production predictions.
- **Acceptance:** pass the published Glicko-2 example, empty-period uncertainty behavior, input validation, and determinism tests; later compare Elo/Glicko-2 on identical chronological folds.
- **Rollback:** remove the isolated module and its tests/ADR; no existing Elo paths are modified.
