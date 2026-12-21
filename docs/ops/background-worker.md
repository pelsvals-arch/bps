# Фоновый worker

Работа разделена на два контура.

## Hot worker

`betdash-worker.service` — отдельный длительно работающий процесс, который владеет периодическими задачами:

- `Collector.start()` — опрос линий букмекеров каждые `POLL_SECONDS` секунд (по умолчанию 120);
- `Trainer.start()` — инкрементальный пересчёт прогнозов с тем же интервалом;
- часовые задачи-писатели разнесены по минутам часа, чтобы не держать блокировку записи SQLite одновременно: `refresh_closing_lines` в `:05`, `backfill_clv` в `:20`, `backfill_prediction_outcomes` (плюс подтяжка результатов и линковка) в `:35`; ежедневный maintenance — в `04:40`. `backfill_clv` пишет только изменившиеся closing-цены, а CLV/исходы коммитятся чанками, поэтому каждая транзакция короткая и коллектор не упирается в `database is locked`.

Из json-family фида опрашивается только `fonbet`: `pari`, `fonbet` и `bettery`
отдают один и тот же `/events/list` (различаются лишь хост и `scopeMarket`),
поэтому три адаптера писали одну и ту же цену трижды. В консенсусе эти метки
считаются **одним источником** (`SOURCE_GROUPS` в `markets/consensus.py`,
`MIN_CONSENSUS_SOURCES = 1`): де-виг делается по источнику, покрытие
показывает число независимых источников, а не число ярлыков. Дополнительно
независимые линии дают `winline` и `marathon`.

`pari` и `bettery` — исторические дубликаты того же json-family фида и в
текущем наборе адаптеров не опрашиваются (в `default_adapters()` есть только
`fonbet`, `marathon` и `winline`), поэтому
их health-строки остаются старыми. `Repository.status()` пересчитывает свежесть
по `last_success`, а doctor помечает такие адаптеры как `stale_adapters`; это
не значит, что они отдали ошибку, а значит, что новых данных у них нет.

Hot worker намеренно дешёвый: он не запускает полное сравнение бэкендов и переобучение с нуля, а прогнозы считает в пределах бюджета `PREDICTION_REFRESH_BUDGET_SECONDS` (по умолчанию 45 секунд на проход). События, на которые бюджета не хватило, попадают в очередь `pending_prediction_uids` и обрабатываются в следующих проходах.

Прогнозы начавшихся, но ещё не завершённых матчей сохраняются: строки живут до появления результата, чтобы исход можно было засчитать. Удаляются они только после того, как матч разрешён (`results` или `prediction_result_links`), либо когда с начала матча прошло больше `PREDICTION_KEEP_DAYS` (по умолчанию 21 день). Завершённые исходы и score distributions для калибровки/CLV воркер чистит отдельно по `PREDICTION_ARTIFACT_KEEP_DAYS` (по умолчанию 90 дней). В ежедневном maintenance воркер также сливает дубли canonical events (одинаковые участники + час старта) при `DEDUP_AUTO_APPLY=true` (по умолчанию); группы с конфликтующими результатами пропускаются. Воркер перед засчитыванием исходов сам строит линковку «прогноз → результат» по паре игроков и дате (допуск ±1 день), поэтому результаты из другого источника (`espn:*`) тоже попадают в `prediction_outcomes`.

Юнит ограничивает память: `MemoryHigh=3700M`, `MemoryMax=4G`, `MemorySwapMax=1G`.
Порог `MemoryHigh` держится близко к `MemoryMax`, потому что cgroup считает и
page cache от чтения базы: при низком soft-лимите ядро душит воркер в
reclaim на обычных запросах, и шаг не завершается.

## Maintenance

`betdash-maintenance.service` + `betdash-maintenance.timer` (ежедневно в 04:30, `Persistent=true`, случайная задержка до 10 минут) выполняют тяжёлую работу: walk-forward OOF, полное обучение, сравнение бэкендов симуляцией и метрики. Результат пишется только в файлы, без записи в БД, checkpoint или прогнозы:

- `data/checkpoints/trainer_model.pkl` и `data/checkpoints/trainer_model.json` — обученная модель с метаданными (hot worker подхватывает её на лету);
- `data/checkpoints/trainer_maintenance_report.json` — отчёт последнего прогона.

Юнит maintenance ограничен `MemoryHigh=8G`, `MemoryMax=12G`, `MemorySwapMax=4G` и запускается с `Nice=10`, чтобы не мешать hot worker.

Запуск вручную:

```bash
systemctl --user start betdash-maintenance.service
PYTHONPATH=src python3 -m betdash.app --maintenance
PYTHONPATH=src python3 -m betdash.app --maintenance-report
```

Дашборд под systemd запускается с `DASHBOARD_WORKERS_ENABLED=0`, поэтому не создаёт второй копии планировщиков. Прямой запуск Streamlit без systemd по-прежнему может запускать воркеров сам.

## Установка

```bash
PYTHONPATH=src DB_PATH=/abs/path/to/data/betdash.sqlite python3 -m betdash.app install-worker
PYTHONPATH=src python3 -m betdash.app install-service
systemctl --user daemon-reload
systemctl --user restart betdash.service
systemctl --user status betdash-worker.service
systemctl --user list-timers betdash-maintenance.timer
```

`install-worker` пишет `~/.config/systemd/user/betdash-worker.service`, `betdash-maintenance.service` и `betdash-maintenance.timer`, включает worker и таймер (`systemctl --user enable --now`) и сразу их запускает. `DB_PATH` фиксируется в юнитах на момент установки — это важно, если код запускается из worktree, а данные лежат в другом каталоге.

## Диагностика

```bash
systemctl --user is-active betdash-worker.service
journalctl --user -u betdash-worker.service -n 50 --no-pager
journalctl --user -u betdash-maintenance.service -n 50 --no-pager
tail -f data/logs/betdash-worker.log data/logs/betdash-worker.err.log
PYTHONPATH=src python3 -m betdash.app doctor
```

Нормальное состояние: `active (running)`, `NRestarts=0`, свежие `last_success` у работающих адаптеров, рост `odds_snapshots` и `predictions`. При этом `betboom`/`winline` остаются `degraded`, если их публичные эндпоинты не отвечают.

Если метрика `backend_comparison` в `model_runs` помечена `_meta.stale=true`, сравнение бэкендов давно не обновлялось — проверьте отчёт maintenance.

## Рост размера БД

`odds_snapshots` пишется каждые несколько секунд, и до 90 % строк — это повтор
цены, которая не менялась. Обслуживание:

```bash
# сколько мусора (по умолчанию dry-run, ничего не меняет)
.venv/bin/python -m betdash.app compact-snapshots
# удалить повторы и лишние индексы; --vacuum переписывает файл (нужен остановленный worker)
systemctl --user stop betdash-worker.service
.venv/bin/python -m betdash.app compact-snapshots --apply --vacuum
systemctl --user start betdash-worker.service
```

`compact-snapshots` оставляет первую **и последнюю** строку каждой серии
одинаковых цен (partition по `event_uid, bookmaker, market, outcome, line_key,
adapter_version`), не трогает live-строки и удаляет избыточные индексы
`idx_odds_snapshots_upsert_key` и `idx_odds_snapshots_adapter_version`.
Последняя строка серии нужна, чтобы неменявшаяся цена всё ещё попадала в окна,
которые отсчитываются назад от старта матча (closing lines смотрят на 24 часа):
если хранить только начало серии, событие с давно застывшей ценой потеряет
closing line. Побочный эффект: в бэктесте меньше точек принятия решения
(уникальные `observed_at`), потому что исчезают опросы без изменения цены.

Коллектор теперь склеивает повторы ещё на входе
(`save_ingest_batch(..., collapse_repeats=True)`): если цена не изменилась,
новая строка не пишется, а у последней строки серии обновляется `observed_at`.
Поэтому серия всегда «свежая» для окон closing lines, а база не растёт
на 90 % впустую. Старые повторы убирает `compact-snapshots`.

## Удаление

```bash
PYTHONPATH=src python3 -m betdash.app remove-worker
```

Эта команда останавливает и отключает worker и таймер maintenance, удаляет юниты и делает `daemon-reload`. Дашборд остаётся доступным, но фоновый сбор, обучение и обслуживание прекращаются.
