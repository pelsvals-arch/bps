# Фоновый worker

`betdash-worker.service` — отдельный длительно работающий процесс, который владеет периодическими задачами:

- `Collector.start()` — опрос линий букмекеров каждые `POLL_SECONDS` секунд (по умолчанию 90);
- `Trainer.start()` — пересчёт прогнозов и состояния модели с тем же интервалом;
- `backfill_prediction_outcomes()` — подтяжка результатов к сохранённым прогнозам каждые `max(300, POLL_SECONDS * 5)` секунд.

Дашборд под systemd запускается с `DASHBOARD_WORKERS_ENABLED=0`, поэтому не создаёт второй копии планировщиков. Прямой запуск Streamlit без systemd по-прежнему может запускать воркеров сам.

## Установка

```bash
PYTHONPATH=src DB_PATH=/abs/path/to/data/betdash.sqlite python3 -m betdash.app install-worker
PYTHONPATH=src python3 -m betdash.app install-service
systemctl --user daemon-reload
systemctl --user restart betdash.service
systemctl --user status betdash-worker.service
```

`install-worker` пишет `~/.config/systemd/user/betdash-worker.service`, включает его и сразу перезапускает. `DB_PATH` фиксируется в юните на момент установки — это важно, если код запускается из worktree, а данные лежат в другом каталоге.

## Диагностика

```bash
systemctl --user is-active betdash-worker.service
journalctl --user -u betdash-worker.service -n 50 --no-pager
tail -f data/logs/betdash-worker.log data/logs/betdash-worker.err.log
PYTHONPATH=src python3 -m betdash.app doctor
```

Нормальное состояние: `active (running)`, `NRestarts=0`, свежие `last_success` у работающих адаптеров, рост `odds_snapshots` и `predictions`. При этом `betboom`/`winline` остаются `degraded`, если их публичные эндпоинты не отвечают.

## Удаление

```bash
PYTHONPATH=src python3 -m betdash.app remove-worker
```

Эта команда останавливает и отключает worker, удаляет юнит и делает `daemon-reload`. Дашборд остаётся доступным, но фоновый сбор и обучение прекращаются.
