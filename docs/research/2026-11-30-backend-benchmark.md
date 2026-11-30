# Бенчмарк модельных бэкендов на реальной БД — 2026-11-30

## Цель

Проверить, какие из установленных бэкендов (`logreg`, `hist_gb`, `catboost`, `xgboost`, `lightgbm`) дают измеримую пользу на существующей истории BetDash. Отчёт исследовательский: он не рекомендует ставки и не гарантирует будущий edge.

## Окружение

- Python: 3.14.10
- scikit-learn: 1.9.1
- catboost: 1.2.10
- xgboost: 3.4.1
- lightgbm: 4.7.0
- Все бустеры установлены как необязательные пакеты; обязательные зависимости проекта не изменились.
- Тесты после внедрения: `pytest -o addopts="" -q -p no:cacheprovider` → 580 passed.
- `ruff check .` и `ruff format --check .` — чисто.

## Данные

Чтобы не изменять рабочую БД пользователя, была создана копия:

- Источник: `/home/bfg/Документы/Проект по умолчанию/data/betdash.sqlite` (80 453 632 байт)
- Копия для бенчмарка: `data/benchmark-copy.sqlite` (создана через sqlite3 `.backup`)

Состояние копии:

- `odds_snapshots`: 181 076
- `predictions`: 972
- `events`: 0
- `results`: 0
- `predictions.actual_outcome IS NOT NULL`: 0
- `predictions.raw_model_prob IS NOT NULL`: 486
- `predictions.market_prob IS NOT NULL`: 68

## Выполненные команды

```bash
PYTHONPATH=src DB_PATH=data/benchmark-copy.sqlite python3 - <<'PY'
from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.trainer import Trainer
repo = Repository(Settings().db_path)
run = Trainer(repo, Settings()).step()
print(run.run_id)
PY
```

Получен `run_id`: `fcde4d0c-d850-41a1-8db2-11d46fb30998`.

```bash
PYTHONPATH=src DB_PATH=data/benchmark-copy.sqlite python3 -m betdash.app benchmark-backends
```

Команда работает в read-only режиме и печатает JSON с `run_id`, `created_at` и `backend_comparison`.

## Результат

В последнем run:

- `model_backend`: `logreg`
- `oof_samples`: 0
- `oof_denominator`: 0
- `backend_comparison`: `{}`

Причина: в БД много снимков коэффициентов, но нет канонических событий и результатов с исходами. `Trainer._collect_new_rows` требует событие и результат, поэтому OOF-строк не возникло. Порог в 30 OOF-наблюдений не пройден ни одним бэкендом; auto-режим остановился на безопасном `logreg`.

## Вывод

Инфраструктура бэкендов работает и безопасна: низкий OOF-порог и запасные `hist_gb`/`logreg` не допускают выбор бустера по шумной выборке. Но текущие данные не позволяют сказать, какой бустер полезнее: для этого нужны сопоставленные исходы матчей.

Попытка получить исторические результаты из публичного архива Jeff Sackmann через GitHub завершилась 404, поэтому внешние данные в этот бенчмарк не импортировались.

## Что дальше

1. Восстановить канонические `events` и `results` из доступного источника исходов.
2. Повторить `Trainer.step()` и `benchmark-backends` на копии БД.
3. Сравнить бэкенды по `log_loss`, `brier`, `n` и только при `n >= 30`; выбор делать на `raw_model_prob`, а не на блендованном `model_prob`.
4. Не считать этот отчёт доказательством преимущества CatBoost, XGBoost или LightGBM.

## Ограничение

Это исследование на исторических данных, а не гарантия будущего edge и не основание для ставок. Проект остаётся локальным paper-only инструментом.
