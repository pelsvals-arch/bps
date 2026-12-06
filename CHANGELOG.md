# Changelog

## Unreleased

### Added
- Unified CLI/legacy flags parity; `doctor` command; SQLite backup/maintenance commands.
- Tray autostart and 24/7 user systemd service management.
- CI quality gates: ruff check/format, pyright, pytest+coverage, pip-audit; pre-commit config.
- Snapshot freshness in `status`/`doctor`; adapter degraded/error observability.
- Root `README.md` and `docs/ops/quality-gates.md`; CI/Make lint+format cover `scripts/`.

### Changed
- Median consensus over per-book de-vig probabilities.
- Deterministic collector payload hash (sha256).
- Repository `status()`/read-only connection support for non-mutating checks.

### Fixed
- Tray AppIndicator backend/start-now behavior for KDE Wayland.
- Autostart/systemd path quoting for paths with spaces.
- Broad silent exception handlers replaced with logging in key paths.
- Winline/collector: "empty snapshot" (no market frames) is treated as degraded no-data, not an error-counter inflation; daily forecast hardened (repo path/canonical name, feature-coverage + market/neutral fallback).
