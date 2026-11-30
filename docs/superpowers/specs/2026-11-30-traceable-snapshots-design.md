# Адресное повышение прослеживаемости снимков — design

Дата: 2026-11-30
Статус: согласовано (подход 2, «адресный»)

## Intent

Внести в BetDash разумное подмножество практик с russianinternetforum.ru, которое даёт выгоду без превращения локального research-инструмента в betting-платформу. Приоритет: прослеживаемость состояния и свежести, воспроизводимость валидации, безопасное восстановление после разрыва.

## Goals

1. Единый ключ дедупликации в `collector.py` и `schema.sql`.
2. Возможность distinguish оригинальный снимок от correction без перезаписи истории.
3. Видимость возраста/версии данных и неполного среза в дашборде и отчётах.
4. Point-in-time проверка признаков и выровненный embargo между `BacktestEngine` и `Trainer`.
5. Reconnect/backoff + snapshot-on-reconnect в websocket-адаптере.
6. Короткие runbook-шаблоны для stale odds и replay.

## Non-goals

- Размещение ставок, работа с аккаунтами, публичный сервер, новые внешние зависимости.
- Полная трёхслойная архитектура raw/canonical/derived, feature store, quarantine, tracing/SLO-движок.
- Удаление или перезапись существующих исторических строк.
- Автоматический merge маппингов по строковому сходству.

## Constraints

- Локальный личный инструмент; SQLite — источник истины; `odds_snapshots` остаётся append-only.
- Старые строки должны продолжать читаться: новые колонки допустимы только с `NULL`/default.
- Никаких изменений в лицензионной политике исторических источников.
- Все изменения покрываются тестами; `git status` после работы — только намеренно изменённые файлы.

## Approaches

1. **Минимальный** — только UI-бейджи и docs. Отвергнут: не исправляет рассинхрон дедупа и историю исправлений.
2. **Адресный** (выбран) — одна миграция + точечные изменения в инжесте, валидации, UI, транспорте и docs. Даёт основную выгоду при управляемом риске.
3. **Полная архитектура сайта** — отвергнута как избыточная для локального проекта.

## Decisions

### Схема БД (`db/schema.sql` + Alembic-миграция)
Добавить в `odds_snapshots`:
- `source_event_id TEXT` — идентификатор события у провайдера;
- `payload_hash TEXT` — хэш исходного payload для воспроизводимости;
- `market_version TEXT` — версия рыночного состояния, если известна;
- `correction_type TEXT` — `NULL` для обычного снимка, иначе тип исправления;
- `supersedes INTEGER` — ссылка на заменяемую (исходную) запись;
- `run_id TEXT` — идентификатор backfill/replay-запуска.

UNIQUE-ключ привести к виду, который реально используют `collector.py` и `repository.save_snapshots`: `(event_uid, bookmaker, market, outcome, line_key, observed_at, adapter_version)`.

Correction — новая строка со ссылкой на предыдущую через `supersedes`; исходник не перезаписывается. `ON CONFLICT DO NOTHING` сохраняет идемпотентность.

### Инжест (`ingest/collector.py`)
Одинаково считать `payload_hash` и `source_event_id` для всех адаптеров; дедуп-ключ совпадает с БД. Никакой автоматической замены данных.

### Replay-хелпер (`backtest/replay.py`)
Небольшой CLI/функция: читает диапазон по `event_uid`/`run_id`, печатает число снимков, расхождения по `payload_hash` и список `supersedes`. Не меняет БД без явного флага.

### Валидация (`backtest/engine.py`, `models/trainer.py`, `models/features.py`)
- Point-in-time тест: фичи не читают записи с `available_at > prediction_time`.
- Embargo `Trainer._walk_forward_oof_rows` выровнен с `BacktestEngine`.
- Сегментные отчёты калибровки с знаменателем и версией данных/модели рядом с метрикой.

### UI (`app/dashboard.py`, `dashboard_helpers.py`)
Рядом с ключевыми метриками показывать: возраст данных, версию расчёта/модели, признак неполного среза. Явные состояния `stale / suspended / unavailable` вместо «тихого» старого значения.

### Транспорт (`adapters/winline.py` или общий base)
Backoff с ограничением частоты реконнектов; после reconnect — запрос свежего snapshot/cursor перед продолжением deltas. Heartbeat vs тишина различаются.

### Docs
`docs/runbooks/stale-odds.md` и `docs/runbooks/replay.md` — короткие шаблоны по структуре сайта: impact, detection, timeline, mitigation, reconciliation, exit criteria.

## Remaining to builder

Точные имена колонок и порядок миграции фиксируются в плане. Реализация — по TDD: тест → код → проверка. Финальная верификация: `pytest`, smoke-проверка импортов и дашборда, `git status`.
