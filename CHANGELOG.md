# Changelog

## Unreleased

### Added
- Unified CLI/legacy flags parity; `doctor` command; SQLite backup/maintenance commands.
- Tray autostart and 24/7 user systemd service management.
- CI quality gates: ruff check/format, pyright, pytest+coverage, pip-audit; pre-commit config.
- Snapshot freshness in `status`/`doctor`; adapter degraded/error observability.

### Changed
- Median consensus over per-book de-vig probabilities.
- Deterministic collector payload hash (sha256).
- Repository `status()`/read-only connection support for non-mutating checks.

### Fixed
- Tray AppIndicator backend/start-now behavior for KDE Wayland.
- Autostart/systemd path quoting for paths with spaces.
- Broad silent exception handlers replaced with logging in key paths.
