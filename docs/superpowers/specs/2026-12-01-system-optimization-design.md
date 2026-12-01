# Design: System Optimization Pass — BetDash (2026-12-01)

## Intent

Выполняется полный механический оптимизационный проход по текущему состоянию
BetDash-системы после аудита (runtime, БД, логи, производительность).

## Goals

1. **Data hygiene**: удаление устаревших SQLite-копий (~250 МБ):
   - `data/betdash-before-future-lines.sqlite` (+shm/wal) — артефакт эксперимента;
   - worktree-копии: `data/benchmark-copy.sqlite`, `data/future-lines-copy.sqlite`.
2. **DB retention**: prune `odds_snapshots` старше 90 дней (dry-run → real),
   VACUUM (через существующий `prune_old_snapshots`).
3. **Ops wiring**: переустановка systemd user-сервисов из каноничного корня
   репозитория, сведение путей к состоянию tray/autostart.

## Non-goals (отложить, требуют решений)

- Оптимизация памяти тренера (TabPFN backend caching/persistence).
- Устранение missed runs APScheduler.
- Изменение политики retry адаптеров (DNS-замедление — внешнее).

## Approaches considered

- **A. Механический cleanup + prune + reinstall** (выбран): безопасно,
  даёт измеримый выигрыш, не меняет поведение.
- **B. Продуктовые оптимизации сначала** — отложено (рискованно без отдельных решений).

## Verification

- `betdash.app doctor` — целостность БД, adapter status;
- `systemctl --user status` — сервисы running;
- размер `data/betdash.sqlite` после prune+VACUUM.

## Rollback

- Копии БД до prune не создавались: перед удалением копий — backup через
  `betdash.app backup` (backup API, non-destructive). Сделано до cleanup.
