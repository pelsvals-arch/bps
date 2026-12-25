# Betdash — состояние проекта

> **Актуальный статус betting-training 2026-12-25.** Matched-subset pre-match gate: CLI `betting-training --holdout-days 60`, API `/betting-training`, maintenance report `betting_training`, match-clustered 2000-resample bootstrap. Исправлен приоритет resolver (`results` > `sackmann_matches` > `canonical_events`) и добавлено mixed-script exact-surname правило; linker поднял связи 588 → 945, matched subset 152 → 219 матчей / 438 пар. Реальный отчет `NO_GO`: модель log-loss 0.706094 хуже market 0.527867, bootstrap delta [−0.253, −0.105], settled CLV n=432 avg=−0.019136. Оставшиеся ~4858 нелинкованных событий не имеют совпадений фамилий с результатами ±1 день (потолок данных); на matched holdout чистая модель хуже market, blending к market монотонно улучшает log-loss. PR #18 (linking) и PR #19 (4.5x ускорение resolver) в `origin/main`. Нет GO/NO_GO bypass и нет реальных ставок.

> **Актуальный статус 2026-12-24.** PR #12 merged в `origin/main` (`db8a37b`). Контракт бэкендов: readiness по fit+predict smoke (`backend_probe_report()`), `AUTO_BACKEND_CANDIDATES=(logreg,hist_gb,catboost)`, явные `BackendPredictionError`/`fit_errors`/`fallback_reason`, без молчаливого 0.5. Артефакт format 3: подписанный ZIP с нативными payload (skops для sklearn, CatBoost `.cbm`, XGBoost JSON; TabPFN/LightGBM — signed-pickle компонент), ключ вне `checkpoint_dir`. LightGBM в карантине по CVE-2026-92786. Покрытие: `api.py` 99%, `cli.py` 100%, `forecast_quality.py` 100%, `db/maintenance.py` 96%, общий 97.86%. Ruff включает `UP,RUF100,SIM,B905`; все гейты зелёные. Сервисы worker/dashboard active, `doctor` без warnings. Детали: `docs/ops/model-backends.md`, `docs/superpowers/specs/2026-12-24-backend-contract.md`, `docs/superpowers/plans/2026-12-24-backend-contract.md`.

> **Текущая ветка (2026-12-20):** `grok/perf-improvements` с hot-path defaults `POLL_SECONDS=120`, `SNAPSHOT_KEEP_DAYS=60`, `SNAPSHOT_PRUNE_INTERVAL_HOURS=12`, `PREDICTION_KEEP_DAYS=21`, `PREDICTION_REFRESH_BUDGET_SECONDS=45`, `MAX_PREDICTIONS=1500`. Сюда выборочно перенесены безопасные правки из `feat/worker-24-7-split` (systemd status/health, stale adapters, абсолютный `.env`, CLI help, hermetic sqlite tests) и `optimize/auto-2026-12-19` (exception chaining, генераторы, `r.line`, name resolver). Research-ветка `betdash-next-sandbox` остаётся изолированным экспериментом и в продакшн не мержится. Нижеприведённый блок 2026-12-19 описывает feat-ветку как историю; для текущих значений настроек сверяйтесь с `src/betdash/config.py` и `.env.example`.

> **SQLite remediation 2026-12-21.** Production DB `data/betdash.sqlite` прошла in-place ремонт: `repair-db --apply` (timestamps, orphan cleanup, `settled_missing_outcome`), удалены избыточные индексы (`idx_odds_snapshots_unique_key` и др.), `VACUUM`/`ANALYZE`. Итог: `integrity_check=ok`, `foreign_key_check` чисто, drift `{}`, orphan-счётчики `0`, размер ~2.44 GB → ~2.19 GB. Бэкапы: `data/backups/betdash.pre-repair.20261221-*.sqlite`. Добавлены `rebuild-db` (FK-rebuild из read-only snapshot, `schema_rebuild.sql`), `db-audit` (read-only health/audit), `prune-artifacts`, `--source` у maintenance-команд. Live-схема переведена на FK-enforced snapshot (predictions→model_runs SET NULL, prediction_outcomes→predictions CASCADE, score_distributions→model_runs CASCADE), core write paths покрыты тестами `tests/db/test_schema_rebuild_fk.py`; `trainer._write_model_run` переведён на upsert, чтобы не каскадить удаление score distributions. Canonical dedup доведён: 36/36 групп слиты, dry-run после apply — `mergeable_groups 0`. В worker добавлен weekly `prune_prediction_artifacts` с отдельным `PREDICTION_ARTIFACT_KEEP_DAYS=90` (не `PREDICTION_KEEP_DAYS=21`). Исправлены: `_ensure_odds_snapshot_columns` (не создаёт/не удаляет 223 MB индекс на каждом старте), явный `created_at` в `save_predictions`/`results` (drift не возвращается), поддержка MCP SDK 2.x (`MCPServer`), ResourceWarning в тестах maintenance. Проверки: `ruff check`, `ruff format --check`, `pyright` 0 errors, полный `pytest` — exit 0, `pip-audit` clean, `pip check` — `No broken requirements found` (непроектные `tabpfn-client`/`browser-use`/`browser-harness` вынесены в `~/.venvs/betdash-tools`, см. `docs/ops/tools-venv.md`); сервисы worker/dashboard/flashscore перезапущены и active.

> **Актуальный статус 2026-12-19 (главный источник истины).** Ветка `feat/worker-24-7-split`, базовый HEAD `87dc9ec`; правки 2026-12-19 закоммичены коммитами `04a21cf` и `2c935dd` и отправлены на origin. Проверки: ruff/format/pyright clean; `pytest` — 2003 passed, coverage 97.34% (гейт 60%); `pytest -W error` тоже проходит в project и clean venv; pip-audit без известных уязвимостей; чистое lock-окружение (`/tmp/bd-clean`, `uv sync --frozen`) тоже проходит 2003 теста. Runtime: worker active (NRestarts=0, RSS ~1.7 ГБ / peak ~2.0 ГБ), maintenance timer active, paper-trade timer active (последний цикл успешен), flashscore active, `betdash.service` исправлен и запущен (health ok). Default poll — 300 с (не 90), maintenance лимиты 8G/12G/4G, `FEATURES_VERSION=baseline-v3`. `ENABLE_TABPFN=false` в `.env`, но auto-выбор бэкендов TabPFN исключает (reference-only), текущий артефакт — `hist_gb`. Ограничения среды: в `.venv` стоят непроектные пакеты (tabpfn-client, browser-use, browser-harness, ROCm torch), из-за которых `pip check` показывает 8 конфликтов; проектные зависимости согласованы, чистое lock-окружение проходит `pip check`. Ниже — исторический снимок 2026-12-09 и дополнения 12-13/14; их коммиты/цифры могут быть устарели, сверяйтесь с блоком выше и `git log`.

## 0. Правки 2026-12-19 (закоммичены)

- `service.render_unit()`: убраны кавычки в `WorkingDirectory`/`StandardOutput` — systemd включал их в путь, из-за чего unit не стартовал; тест обновлён.
- `service_status()` проверяет `LoadState=loaded` + `ActiveState=active` и отдаёт `ok`/`load_state`/`unit_file_state`; `doctor` считает `ok=false`, если сервис не loaded/active, и предупреждает `stale_adapters=N (names)`.
- `repository.status()` пересчитывает свежесть адаптеров по `last_success` (`ADAPTER_STALE_AFTER_SEC=6h`) и возвращает `stale_adapters`/`stale_adapter_names`; `pari`/`bettery` остаются историческими старыми строками (warning, не ошибка).
- `config.py`: `.env` ищется абсолютным путём `PROJECT_ROOT/.env` (`default_env_file()`), `env_ignore_empty=True`; пустой `MAX_DAILY_LOSS` → `inf`; добавлены тесты.
- `cli.install-service` help: только дашборд (collector+trainer+maintenance — `install-worker`); `mcp` help: `--extra mcp`.
- `.env`: mode `600`, `ENABLE_TABPFN=false`, `TABPFN_TOKEN`/`LANGSMITH_*` удалены (если они были в других местах — ротировать).
- Тесты: `tests/test_config.py`, `tests/app/test_service_extra.py`, `tests/db/test_repository_extra_coverage.py`, `tests/app/test_cli_extra.py` (2003 всего).
- `tests/db/test_snapshot_collapse.py` использует общий `sqlite_connection` helper; полный прогон с `-W error` проходит без ResourceWarning.
- docs/`.env.example`: `background-worker.md` — `pari`/`bettery` исторические дубли и `stale_adapters`; poll 300, marathon `new.marathonbet.ru`, missing Settings keys, TabPFN defaults; maintenance 8G/12G/4G; CHANGELOG worker memory 3700M/4G/1G; `FEATURES_VERSION=baseline-v3`, `uv.lock`.
- `betdash.service`/worker перезапущены с новым кодом: оба active, `LoadState=loaded`, `ActiveState=active`, doctor ok, Streamlit `/_stcore/health` 200, в журналах нет новых traceback; health warnings — ожидаемые `degraded_adapters=2` и `stale_adapters=2 (bettery, pari)`.
- Логи: старые err-логи обнулены; `/etc/logrotate.d/betdash` проходит `logrotate --debug`, timer активен, последняя ротация 13:00.
- Карантин (не tracked): `analyze_match.py`, `src/betdash/app/service.py.backup` → `/tmp/kilo/quarantine/`.
- `betdash.service` переустановлен и запущен, health `ok`.

Снимок: **2026-12-09 (исторический)**. Основание: текущий репозиторий, `docs/ops/background-worker.md`, исходники, проверки и история этой сессии.

## 1. Git и коммиты (исторический снимок 2026-12-09)

- **Каталог:** `/home/bfg/Документы/betdash`
- **Пакет:** `betdash` `1.0.0`
- **Репозиторий:** `git@github.com:pelsvals-arch/bps.git`
- **Ветка:** `feat/worker-24-7-split`
- **База:** `main`; `merge-base(main, HEAD)` ранее был `351f015448ece53b4c90fb547cf6a89014c15f5b`.
- **Локальный HEAD:** `9ee46fe2dde531500e05b5599bf64342406d5b40` — `chore(workspace): checkpoint all verified changes`.
- **Коммит `9ee46fe`:** все 72 ранее незакоммиченных файла (64 изменённых + 7 новых), включая пользовательские правки; **не запушен**. Отдельным этим файлом `HANDOFF.md` создаётся после снимка и также не коммитится.
- **Кэш удалённого состояния:** `origin/feat/worker-24-7-split` указывает на `1ac7d4f`; локальная ветка на один коммит впереди. Полная передача на `origin` не выполнена; актуальный `git fetch`/создание PR в этом шаге не проверялись.
- **Ранее отправленные коммиты ветки:** `351f015`, `c42338f`, `ae4272d`, `95c25ae`, `192bc60`, `447c785`, `97ca554`, `56fb513`, `074111f`, `5228d94`, `e8837b5`, `3adae25`, `3705a6d`, `e503bec`, `d550de4`, `20fdb4e`, `33970cb`, `dd56c83`, `1ac7d4f`.
- **PR:** создание Pull Request не подтверждено; `gh` CLI недоступен. Условный URL: `https://github.com/pelsvals-arch/bps/pull/new/feat/worker-24-7-split`.
- Ничего из исходного дерева не удалялось и не откатывалось. Контекст проекта отделён от Git-истории: старая история разговора может быть очищена/сжата без влияния на код.

## 2. Проверка (исторический снимок)

На **коммите `9ee46fe`**, до добавления `HANDOFF.md`, выполнены полные проверки:

```bash
.venv/bin/ruff check src tests
.venv/bin/python -m pytest -q
git diff --check
```

Результат:

- `ruff`: **All checks passed!**
- `pytest`: **TOTAL 12538 statements, 0 missed, 100.00% coverage**; требование 60% выполнено; `FAILED` нет.
- `git diff --check`: чисто.
- Рабочее дерево после коммита `9ee46fe` было чистым; сейчас ожидается только некоммиченный `HANDOFF.md`.

После создания этого файла проверки нужно повторить, но он не влияет на Python-код, тесты или Ruff-конфигурацию.

## 3. Цель и ограничения

- Сделать **betdash работоспособным 24/7** в рамках памяти/CPU; не переписывать модели предсказания, не менять публичный API без отдельного запроса и не ослаблять проверки.
- **Прогнозы завершённых и начавшихся матчей нельзя терять.** Дашборд скрывает завершённые матчи из активных видов, но сохраняет прогнозы и результаты для проверки результативности.
- Сохранять пользовательские изменения. `git reset --hard`, `git clean`, force-push, переписывание опубликованной истории и удаление веток без отдельного явного разрешения не допускаются.
- Модель **Python `>=3.14,<3.15`**; Ruff/Pyright `pythonVersion = 3.14`; formatter/linter target `py314` (`pyproject.toml`).
- Стиль проекта: TDD, `ruff check src tests`, полный `pytest`; coverage gate 60% (фактический прогресс 97.34% на 2026-12-19); форматирование и документация согласованы с существующим кодом. Проектный `AGENTS.md` в корне не найден.

## 4. Архитектура

### 4.1 Hot contour

**`betdash-worker.service`**, `src/betdash/app/worker.py`, `src/betdash/models/trainer.py`.

- `Collector` + `Trainer(..., heavy_work=False)`, запуск каждые `POLL_SECONDS=90`; `max_instances=1`, `coalesce=True`.
- Коллектор опрашивает букмекеров; hot trainer только инкрементально обновляет прогнозы; модель лёгкая, полный backend comparison и полный OOF/metrics не выполняются.
- **Модельный артефакт:** `data/checkpoints/trainer_model.pkl` + `data/checkpoints/trainer_model.json`; загрузка и hot-reload по изменению; атомарная запись; pickle protocol 5; отсутствие/повреждение артефакта не должно ронять worker.
- **Checkpoint:** `data/checkpoints/trainer_checkpoint.json`; отдельно `trainer_maintenance_report.json`.
- **Прогнозы:** в одном длинноживущем `last_run_id`, через `replace_predictions`, а не создание нового prediction run каждый шаг. Новые run id нужны для metrics/`model_runs`, если `last_run_id` отсутствует.
- **Бюджет:** `PREDICTION_REFRESH_BUDGET_SECONDS=60` на проход; при исчерпании события попадают в `pending_prediction_uids` (лимит 1000, дальше откладываются); уже сохранённые строки не теряются. Уже начавшиеся события обрабатываются, но их prediction work не должен обрезаться `_keep_prediction_rows` раньше бюджета.
- **Память unit:** `MemoryHigh=3700M`, `MemoryMax=4G`, `MemorySwapMax=1G`. `MemoryHigh` близко к `MemoryMax`, потому что cgroup учитывает page cache SQLite; слишком низкий soft-limit вызывает reclaim thrashing. Жёсткий OOM-killer остаётся backstop.
- Логирование через `src/betdash/logging_setup.py::configure_logging`; hot step пишет временные метки collection/fit/prediction; `_log_memory_usage`, `data/logs/betdash-worker.log`, `.err.log`.

### 4.2 Maintenance contour

**`betdash-maintenance.service` + `betdash-maintenance.timer`.**

- Timer: `OnCalendar=*-*-* 04:30:00`, `Persistent=true`, `RandomizedDelaySec=600`, `WantedBy=timers.target`; checked active/enabled.
- Service `Type=oneshot`, `Nice=10`, `MemoryHigh=8G`, `MemoryMax=12G`, `MemorySwapMax=4G`.
- `src/betdash/app/maintenance.py::run_maintenance(settings)`.
- `Trainer.run_maintenance()`: walk-forward OOF, полное обучение, backend comparison, metrics; пишет **только** model artifact + metadata + maintenance report; **не пишет** DB, checkpoint или прогнозы.
- Защита race: повторно читает on-disk checkpoint digest перед artifact write; изменившийся checkpoint запрещает запись; `artifact_written=False` означает backend не считается сохранённым; errors/report сохраняются, ошибки artifact-save содержатся; отсутствие checkpoint на digest-check считается unchanged, повреждённый checkpoint — changed.
- CLI: `python -m betdash.app --maintenance`, `--maintenance-report`, `--install-worker`, `--remove-worker`. Есть Typer-команды; установка `install-worker`.

### 4.3 Dashboard

`src/betdash/app/dashboard.py`, Streamlit.

- `StreamlitRuntime(..., heavy_work=False)`.
- `_finished_event_uids(repo)` объединяет `repo.results()` и `repo.linked_prediction_event_uids()`, tolerant к отсутствующим/сломанным методам.
- **`opportunity_feed`, `market_depth`, `model_predictions` исключают завершённые event_uid.**
- **Завершённые прогнозы и результаты не удаляются.** Системный `betdash.service` active; `DASHBOARD_WORKERS_ENABLED=0`; прямой Streamlit без systemd может запускать свои workers.
- Последняя проверка: завершённые матчи не найдены в активных `opportunity_feed`/`model_predictions`; записи остаются в хранилище.

### 4.4 Прочие запущенные компоненты

Checked active in this session:

- `betdash.service`
- `betdash-worker.service`
- `betdash-flashscore.service`
- `betdash-maintenance.timer`
- `betdash-paper-trade.timer`

Current worker snapshot at check time: `MemoryCurrent=3488641024`, `MemoryPeak=3670540288`, `NRestarts=1`; this is a transient runtime value, not a test invariant. Flashscore и paper-trade не входят в основные правки hot/maintenance contour, но включены и активны.

## 5. Главные исправления в `9ee46fe`

### 5.1 24/7 worker + memory

- Лёгкий hot contour / тяжёлый daily maintenance contour вместо полного cold step в 90-секундном worker.
- Ограниченный `_generate_predictions`, `pending_prediction_uids`, `_keep_prediction_rows`, `_merge_deferred_rows`, `_cap_pending_prediction_uids`, preservation уже сохранённых строк для deferred/started events.
- `_build_metrics`, OOF, full fit, backend comparison убраны из hot contour; оставлены `_light_metrics`.
- Model artifact atomic persistence/load/reload, metadata, unique temp names, failure containment, `rows_digest`, features version, `sklearn_version`, `rows_count`, backend/blend fields.
- `run_maintenance`, `maintenance_report`, `render_maintenance_units`, systemd timer/service, `render_worker_unit` memory reduction.
- `fair_odds` фильтрует `float(o) > 1.0` и `math.isfinite(float(o))`; невалидные `inf`, `nan`, пустые/не поддержанные quotes не ломают расчёт; пустой валидный список возвращает `[]`.
- `pythonVersion` correction `3.14` → `3.12`, matching `requires-python`.

### 5.2 Prediction retention and result matching

- `prediction_keep_days=30`; строки хранятся для unresolved/started events до результата либо retention expiry.
- `PREDICTION_REFRESH_BUDGET_SECONDS`, pending queue, deferred preservation; started events удаляются только по resolved links/results, disappeared/moved/retention rules, не молча при kickoff.
- `resolved_uids` получают `results` + `linked_prediction_event_uids`.
- **`prediction_result_links`** связывает prediction event с result event (`confidence`); **`prediction_outcomes`** получает `actual`, `brier`, `log_loss`, `clv`; **`predictions.actual_outcome`** обновляется; `link_prediction_results`.
- Cross-script matching: `name_resolver.translit_cyrillic`, `SackmannNameResolver`, fuzzy aliases/canonical name matching, нормализация; пара игроков + date matching с **±1 day**; Cyrillic canonical names могут соответствовать Latin results.
- `_outcome` сравнивает имена через resolver/canonical form, а не только raw string; конфликтующие source-pairs не блокируются `UNIQUE(event_uid, source)`.
- `backfill_prediction_outcomes` проверяет direct `results.event_uid` и `prediction_result_links`.
- Hourly `_backfill_outcomes` (`max(3600, POLL_SECONDS*5)`, при 90 = 3600s): `link_prediction_results` → `backfill_prediction_outcomes`; `max_instances=1`, `coalesce=True`. Hourly `_refresh_closing_lines`, `_backfill_clv`.
- Прочие worker jobs: snapshot retention `PRUNE...`, `snapshot_prune_interval_hours=24`, `SNAPSHOT_KEEP_DAYS=90`; weekly/daily maintenance source details см. `docs/ops/background-worker.md`; calibration drift Monday 05:00; maintenance model separately 04:30.

### 5.3 Broad verified project changes in checkpoint commit

После проверки всех 72 файлов в `9ee46fe` подтверждены дополнительные безопасные fixes/refactors/tests, не меняющие записанные инварианты. Основные области: adapters, analytics, app, backtest, db, live, markets, models, normalize, results, risk, tennis; `mcp_server`; calibration/logreg scaling; name resolution; score/calibration guards; safe clamping; retry cleanup; `fair_odds`; `pyproject`. Никакие тесты не удалены/пропущены, требования не ослаблены; `git diff --check`, Ruff, full coverage green.

## 6. Ключевые инварианты для сверки с чатами (исторические; актуальные — в блоке выше и разделе 0)

1. `feat/worker-24-7-split`, не `main`; последний проверенный source commit `9ee46fe`, local +1 relative cached `origin`; local commit `9ee46fe` not pushed.
2. **Full test + Ruff + 100% coverage** at `9ee46fe`: `12538`, `0 missed`.
3. **No test weakening**; pre-existing test updates only for intentional changed behavior; additional coverage added.
4. Hot contour `heavy_work=False`, memory `3700M/4G/1G`, `MemorySwapMax=1G`.
5. Maintenance `4G/6G/2G`, `Nice=10`, daily 04:30 + up to 10 min randomized delay, `Persistent=true`.
6. Predictions stay under `last_run_id`; deferred rows preserved; `replace_predictions`, not accumulation under new run ids.
7. Finished events hidden from active dashboard but **never delete predictions/results**; finished state includes `results` + `prediction_result_links`.
8. Prediction retention `30 days`; matching `±1 day`; cross-script names; result links + outcomes + CLV.
9. `fair_odds` rejects `inf`, `nan`, values `<=1`, returns `[]` if none valid; `fair_odds([inf, nan, 2.0]) == [1.0]`.
10. `pythonVersion=3.12`; `requires-python >=3.12,<3.15`.
11. Runtime user `app.slice` `ManagedOOMMemoryPressure=auto`, not `kill`; original CachyOS `ManagedOOMSwap=kill` remains; runtime drop-ins `90-oomd-override.conf`, `50-ManagedOOMMemoryPressure.conf`. This host-level fix is not part of `9ee46fe`.
12. Betdash was previously turned off in chat history; current checked state in this session: all listed units active + maintenance timer enabled.

## 7. Known unresolved / deferred (not claimed fixed)

- Historic `_backfill_outcomes` diagnostic showed expensive name matching; it was moved hourly, but final per-event rescans in `link_prediction_results` were not redesigned. A full cheaper incremental matcher remains possible.
- Backlog collection has been measured at roughly **247–293s for 173–200 rows**, longer than 90s `POLL_SECONDS`, causing `maximum number of running instances reached` / coalescing. Memory no longer hangs, but collection speed remains a scalability issue.
- Historic scheduler shutdown can log `scheduler stop did not finish within 5.0s`, `collector stop did not finish within 5.0s`; bounded shutdown exists, but real stop causes were not fully diagnosed.
- Maintenance digest check is TOCTOU; hot reload occurs at step start; a hot step can potentially overwrite a maintenance artifact written mid-step. Unique temp names alone do not establish artifact ordering across both processes.
- Other deferred review minors include maintenance CLI always exits 0 on reported `errors`, stale `backend_comparison`, null vs `{}`, docs/scheduling details, post-deadline checks already improved, and weekly retention/VACUUM nuances. Check current source before changing; none should be represented as verified failures unless reproduced.
- Coverage 100% proves tested lines, not 24h OOM-freedom, correct prediction quality, financial profit, or every external adapter. Known adapters `betboom`/`winline` may be `degraded` if external endpoints are unavailable.
- Real current business accuracy, `prediction_outcomes` counts, profitability, and remote PR status require fresh DB/remote checks; counts seen in history are not permanent invariants.

## 8. Команды восстановления / проверки

```bash
cd '/home/bfg/Документы/betdash'
git status --short --branch
git log -5 --oneline --decorate
git diff --check
.venv/bin/ruff check src tests
.venv/bin/python -m pytest -q
```

```bash
# Re-tune the Sackmann Elo K factor and surface blend from local history.
# Writes data/elo_tuning.json, which feature building reads without a restart.
.venv/bin/python -m betdash.app tune-elo
# Inspect the result table without touching the config
.venv/bin/python -m betdash.app tune-elo --no-write
```

```bash
# Backend hyperparameter tuning runs on the heavy maintenance contour only.
# Off by default; the winner lands in data/backend_tuning.json after a
# >= 0.0005 OOF log-loss gain over stock defaults (see docs/ops/model-backends.md).
BACKEND_TUNING_ENABLED=1 .venv/bin/python -m betdash.app maintenance
```

```bash
# Drop Sackmann matches where both players stopped playing (dry run is default).
# Keeps every match with at least one recently active player, so the Elo path
# of anyone who can still be predicted is untouched.
.venv/bin/python -m betdash.app prune-players
.venv/bin/python -m betdash.app prune-players --apply
```

```bash
# Collapse consecutive polls that did not change the price (dry run is default).
# The first AND last row of every unchanged run survives, so a price that has
# not moved is still visible to windows counted back from the event start.
# Also drops the two redundant odds_snapshots indexes. The worker must be
# stopped for --vacuum, otherwise the exclusive lock is not granted.
systemctl --user stop betdash-worker.service
.venv/bin/python -m betdash.app compact-snapshots
.venv/bin/python -m betdash.app compact-snapshots --apply --vacuum
systemctl --user start betdash-worker.service
```

```bash
# Apply checked unit rendering + runtime changes
.venv/bin/python -m betdash.app --install-worker
systemctl --user daemon-reload
systemctl --user restart betdash-worker.service
systemctl --user list-timers betdash-maintenance.timer
```

```bash
# Turn betdash back on after an explicit turn-off
systemctl --user enable --now \
  betdash.service \
  betdash-worker.service \
  betdash-flashscore.service \
  betdash-paper-trade.timer
systemctl --user enable --now betdash-maintenance.timer
```

```bash
# Maintenance and diagnostics
systemctl --user start betdash-maintenance.service
.venv/bin/python -m betdash.app --maintenance
.venv/bin/python -m betdash.app --maintenance-report
journalctl --user -u betdash-worker.service -n 50 --no-pager
journalctl --user -u betdash-maintenance.service -n 50 --no-pager
tail -f data/logs/betdash-worker.log data/logs/betdash-worker.err.log
```

## 9. Где что описано

- `docs/superpowers/specs/2026-12-08-worker-24-7-split-design.md`
- `docs/superpowers/plans/2026-12-08-worker-24-7-split.md`
- `docs/ops/background-worker.md`
- `.superpowers/sdd/2026-12-08-worker-24-7-split/progress.md` (локальный ledger; может отсутствовать после очистки scratch)
- `src/betdash/models/model_artifact.py`
- `src/betdash/models/trainer.py`
- `src/betdash/app/worker.py`, `maintenance.py`, `service.py`, `dashboard.py`, `cli.py`
- `src/betdash/analytics/prediction_links.py`, `prediction_outcomes.py`, `market_metrics.py`
- `src/betdash/db/repository.py`
- `src/betdash/config.py`, `pyproject.toml`

## 10. Для сверки с чатами

Сверяйте каждое утверждение с метками **verified**, **committed**, **pushed**, **runtime checked**, **tested**, **known unresolved**. В частности:

- Current HEAD `87dc9ec` is in sync with `origin/feat/worker-24-7-split` (0 ahead/behind) as of 2026-12-19; the old `9ee46fe`/ahead-1 note is historical.
- `full checks passed` applies to the tree they were run on; the 2026-12-19 run includes the uncommitted fixes in section 0 (not committed).
- `active` services is current runtime check, not proof there are no historic restarts; checked `NRestarts=1`, `MemoryPeak`, restarts and logs separately.
- `full coverage` = `12538 statements, 0 missed, 100.00%`, not proof of real-world quality.
- `results preserved` ≠ `results matched`; check `prediction_result_links`, `prediction_outcomes`, `results`, and event id/name/date matching separately.
- `predictions preserved` ≠ `active dashboard shows finished matches`; preservation is intentional, active filtering is intentional.
- `hourly linking` ≠ `hourly model maintenance`; hot worker hourly outcomes vs daily `betdash-maintenance`.
- `memory checks passed` ≠ `RAM/CPU can never exhaust`; cgroup and systemd-oomd remain the final safeguards.
- Stale claims in compressed chats, especially “only 44 predictions”, “no links”, “nothing pushed”, “worker turned off”, or old memory limits `2G/3G`, are superseded by current checks on this snapshot.

## 11. Дополнение 2026-12-13: измерение (track A)

Дизайн и план: `docs/superpowers/specs/2026-12-13-measurement-first-design.md`, `docs/superpowers/plans/2026-12-13-measurement-first.md`.

**committed, не pushed:**

- `605bf21` OOF warm-up `MIN_OOF_TRAIN_ROWS = 500` + `oof_min_train_rows` в metrics; прежние OOF-метрики на почти пустых фолдах больше не завышают log loss.
- `7582f42` самоописывающий holdout: `holdout_split_mode`, `holdout_span_days`, `holdout_days_effective`, `holdout_start_at`; fallback переименован в `fraction_20pct_time_ordered` (80/20 по времени, без перемешивания).
- `2e16937` рыночная фича `p1_consensus` считается через `consensus_prob` (median per-book de-vig), а не по лучшей цене; `FEATURES_VERSION = baseline-v3`.
- `8348292` сортировка импортов (pre-existing I001).
- `f499940` воронка сеттлмента: `skipped_by_reason`, `skipped_by_market`; покрытие по рынкам: `coverage.by_market` (`n_predictions`, `n_settled`, `settle_rate`, `clv_n`, `clv_avg`).
- `f448ba2` тестовые фикстуры OOF опущены ниже warm-up gate.

**runtime checked на `data/betdash.sqlite` (2026-12-13):**

- `settled = 420`, `skipped = 12322`; причины: `no_result = 10984`, `unsupported_market = 1332` (весь `set_handicap`), `unreliable_score = 4`, `unknown_winner = 2`.
- По рынкам: `match_winner` 8186 прогнозов / 312 settled / CLV n=132 avg **−0.0189**; `total_games` 3080 / 108 / CLV n=108 avg **−0.0065**; `game_handicap` 144 / 0; `set_handicap` 1332 / 0.
- Главный блокер качества данных был **`no_result` (89% пропусков)**: у прогнозного события нет связанного результата. Причина — результаты матчей никто не загружал: последняя запись в `results` была `2026-12-02`, хотя прогнозы идут по декабрь. Исправлено коммитом `2ead317`: worker каждый час перед линковкой тянет результаты за 2 дня (`ingest_recent_results`), плюс появилась команда `python -m betdash.app refresh-results --days N [--tour atp]`.
- Ручной бэкфилл `refresh-results --days 12` (2026-12-14): `fetched 3208, stored 3207`; линковка `linked 344, skipped 1582`; сеттлмент вырос **420 → 2434**.
- После бэкфилла coverage: `match_winner` 8234 прогноза / 1536 settled / CLV n=960 avg **−0.0145**; `total_games` 3098 / 880 / CLV n=618 avg **−0.0065**; `game_handicap` 144 / 20; `set_handicap` 1338 / 0. Остаток `no_result` (9018) — в основном выставочные/ITF-матчи и события без результата у источника, а не ошибка линковки.
- `betdash-maintenance.service` падает: 2026-12-11 ABRT (4.3G peak), 2026-12-13 killed 15/TERM после 39 мин (4.3G peak). Исправлено в `65b6569`: лимиты `MemoryHigh=8G`, `MemoryMax=12G`, `MemorySwapMax=4G`, `TimeoutStartSec=2h`, `TimeoutStopSec=120` (машина: 30G RAM, ~12G available). Юнит переустановлен и `daemon-reload` выполнен.
- Ветка запушена: `git push origin feat/worker-24-7-split` → `1ac7d4f..65b6569` (42 локальных коммита ушли на origin, без force).
- `ruff check src tests` — clean; полный `pytest -q` — exit 0, coverage 98.36% (гейт 60% пройден).

## 12. Дополнение 2026-12-14: усиление модели (track B, в работе)

Дизайн/план: `docs/superpowers/specs/2026-12-14-stronger-model-design.md`, `docs/superpowers/plans/2026-12-14-stronger-model.md`.

**committed, не pushed (локально, ветка впереди origin на 6 коммитов после этого handoff-коммита):**

- `f05d233` `collect_backend_oof` принимает `min_train_rows` и пробрасывает в `walk_forward_windows` (OOF бэкендов уважает warm-up).
- `602071f` выбор бэкенда по OOF с warm-up: `MIN_BACKEND_SELECTION_SAMPLES = 200`, `BACKEND_SELECTION_MARGIN = 0.02`, окно/embargo как у основной OOF; причины `insufficient_samples|best_oof|no_logreg_baseline|kept_logreg_margin`; в state/metrics пишется `backend_selection`.
- `ed7b1c1` выбор метода калибровки по рынку только в heavy-режиме (`compare_calibration_methods` на OOF-парах без holdout); по умолчанию isotonic, переключение только при `clear` победителе; в metrics `calibration_methods`, `calibration_selection`.
- `412914e` holdout-качество по рынкам: `holdout_by_market` (те же поля, что у `holdout`) + фиксы сортировки scored-кандидатов и blend-теста под новый порог выборки.
- `1dffdbd` тест `test_maintenance_units_render` приведён к поднятым лимитам maintenance (8G/12G/4G/2h).

**tested:**

- `.venv/bin/ruff check src tests` — clean.
- `PYTHONPATH=src .venv/bin/python -m pytest -q` — pass, 98.43% coverage (gate 60%).

**runtime/blocked:**

- Worker восстановлен (stale lock PID 740 удалён, `betdash-worker.service` active, PID 48440 на момент проверки). Checkpoint `baseline-v3`, `processed_rows=200`, `backlog=True`, `last_snapshot_id=13507140`.
- Свежий maintenance-прогон с новыми полями **не выполнен**: для честного OOF нужен warm-up 500 и выборка ≥2000 строк; при 200 строках отчёт будет `insufficient_samples`/пустой OOF. Запускать после накопления строк: `BETDASH_MODEL_BACKEND=auto PYTHONPATH=src .venv/bin/python -m betdash.app --maintenance`, затем проверить `data/checkpoints/trainer_maintenance_report.json` на `backend_selection`, `calibration_methods`, `calibration_selection`, `holdout_by_market`.
- Track C остаток (по порядку A>B>C): латентность сбора 247–293s vs `POLL_SECONDS=90` (coalesce/max-instances), CI data-quality gates, compaction snapshots (dry-run давал 15,102/1,503,869 — не стоит).
## 13. Maintenance evidence (2026-12-14, fixed code)

- Fixed process defects from chats (Mistral/ChatGPT/Z.ai): `src/betdash/models/trainer.py` now exposes `edge_verdict` (`market_baseline_available`, `model_beats_market_log_loss/brier`, rule = `model_log_loss < market_log_loss` on same holdout); `auto` compares prod backends only (tabpfn reference-only); `app/maintenance.py` uses `Repository(..., init=False)` so manual maintenance runs alongside worker (previous attempt failed with `sqlite3.OperationalError: database is locked` on schema init). Scripts ruff/format fixed. Commits `3f50435`, `8dd4931`, pushed to `main`/`feat/worker-24-7-split`.
- Fresh heavy maintenance (`BETDASH_MODEL_BACKEND=auto`, 2026-12-14T07:06:58Z, 491s, peak RSS ~9.1 GB): `rows=2000`, `oof_rows=1399`, `artifact_written=true`, `backend_type=lightgbm`, `backend_selection={selected: lightgbm, reason: best_oof, n: 1399, log_loss: 0.6792, margin: 0.0273}` (logreg OOF log_loss 0.7065). OOF log_loss 0.7065? (logreg comparison 0.7065; selected lightgbm 0.6792) / overall OOF brier 0.2502.
- Holdout (n=400, `fraction_20pct_time_ordered`): log_loss 0.6999, brier 0.2524, ECE 0.1267, AUC 0.528; calibrated ECE 0.0586/log_loss 0.6901/AUC 0.582. `market_n=0`, `market_log_loss=null` => `edge_verdict.market_baseline_available=false` (cannot claim edge over market on this holdout).
- Root cause of missing market baseline: processed rows window is ~2026-09-26..2026-10-06 but DB odds snapshots cover only ~2026-11-30..2026-12-14, so holdout rows have no `market_p1`. Next proof step: accumulate fresh processed rows from current snapshot window, rerun heavy maintenance, then compare model vs de-vig market on same holdout and evaluate CLV (same-book vs consensus, bootstrap by `event_id`, coverage>=2).
- Real settled CLV remains negative (`match_winner` -0.0145 n=960, `total_games` -0.0065 n=618, `game_handicap` -0.0394 n=18; 9018 no_result / 1338 unsettled set_handicap). No money gate.
