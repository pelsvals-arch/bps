# Productivity & Model Backends — дизайн

Статус: согласовано пользователем («делай все», 2026-11-30). Подход: все три направления из аудита готовности плюс расширение модельного ряда.

## Намерение

BetDash должен быть не просто сборщиком котировок и исследовательским дашбордом, практичным локальным инструментом: показывать честный edge модели против рынка, предупреждать о риске до внесения записи в журнал, давать проверяемую оценку качества и уметь сравнивать несколько модельных движков. При этом проект остаётся локальным, paper-only и без автоматического исполнителя ставок.

## Почему именно это

Аудит готовности показал:
- `roi`, `clv`, `max_drawdown` в метриках тренера остаются `None`, `delta_log_loss` спрятан внутри `market_comparison`;
- CLI `signals` считает edge как `model_prob − 1/odds` (сырая вероятность без девига), а UI — как `best_odds × consensus_prob − 1` (рыночный консенсус, не модель);
- `RiskEngine` существует, но не вызывается из `BetJournal.place`;
- alpha бленда и изотоническая калибровка обучаются и оцениваются на одних и тех же OOF-строках;
- line-рынки почти не валидируются; в реальной БД BetBoom и Winline в статусе degraded;
- в репозитории есть только optional `catboost>=1.2` (по умолчанию выключен) и `LogisticRegression`; `xgboost`, `lightgbm`, `catboost` в окружении не установлены.

## Цели

1. **Честный edge.** Ввести `analytics/edge.py` с функцией, которая сравнивает `model_prob` с девигированной рыночной вероятностью (`consensus_prob`) и показывает покрытие, свежесть и статус. CLI и UI показывают именно модель-vs-рынок, а не сырой `1/odds` и не рыночный консенсус.
2. **Честные метрики.** Заполнить OOF-метрики `roi`, `clv`, `max_drawdown`, `delta_log_loss` с знаменателями и версиями данных/модели; вывести их в дашборд вместе с сегментной калибровкой.
3. **Риск до журнала.** Подключить `RiskEngine` к `BetJournal.place`: вычислять экспозицию по открытым ставкам и дневной убыток по закрытым, сохранять reason codes в записи ставки, блокировать `kill_switch` и требовать явный override для `skipped`.
4. **Несколько моделей.** Ввести `models/estimators.py`: реестр бэкендов `logreg`, `hist_gb`, `catboost`, `xgboost`. Добавить optional extra `xgboost`, сохранить optional `catboost`. По умолчанию `model_backend=auto`: выбрать лучший доступный бэкенд по OOF log-loss; при отсутствии внешних библиотек использовать `HistGradientBoostingClassifier` из sklearn.
5. **Раздельная калибровка.** Выделить финальный хронологический holdout для alpha/isotonic: параметры обучаются на первой части OOF, оценка — на последней. Метрики holdout показываются отдельно.
6. **Надёжность потока.** Добавить общий ретрай/бэкофф в коллектор для пустых/ошибочных ответов адаптеров и явные причины деградации; сохранить уже сделанный Winline backoff. Никаких обходов капч, авторизаций или Qrator.
7. **Валидация line-рынков.** Добавить отчёт по line-рынкам с знаменателями, чтобы стало видно, где модель действительно предсказывает, а где просто повторяет рынок.

## Не-цели

- Ставки деньгами, автоматическая отправка ордеров, работа с аккаунтами букмекеров.
- Публичный сервер, доступ извне локальной машины.
- Новые тяжёлые обязательные зависимости: `catboost` и `xgboost` остаются optional; mandatory сетевой стек не меняется.
- Полная архитектура raw/canonical/derived, feature store, tracing/SLO-движок, quarantine с отдельным UI.
- Удаление или перезапись исторических строк; `odds_snapshots` остаётся append-only.
- Обход лицензионных ограничений и перераспределение исторических архивов.

## Ограничения

- Python `>=3.12,<3.15`; SQLite WAL — источник правды; Streamlit — локальный UI.
- Обязательные тесты: `pytest`; линтеры: `ruff check`, `ruff format --check`, `pyright`. В окружении `pytest-cov` отсутствует, поэтому локальные прогоны используют `-o addopts=""`; CI сохраняет проверку покрытия.
- Любая новая метрика должна очень явно помечаться как симуляция/paper, если она не подтверждена расчётами по реальным рассчитанным ставкам.
- Знаменатель и версия данных/модели показываются рядом с каждой метрикой, где они есть.
- Возврат `None` и надпись `n/a` допустимы только когда данных реально недостаточно; молчаливое скрытие edge запрещено.
- Обратная совместимость: `Snapshot`, `Settings.enable_catboost`, CLI `signals`, существующие тесты и формат БД не ломаются без миграции/обновления тестов.

## Подходы и выбор

1. **Только честный сигнал.** Быстро дать UI/CLI edge и метрики. Плюс: минимальный diff. Минус: модель остаётся одинарной, риск не enforcement, данные ненадёжны.
2. **Только доверие к модели.** Holdout, валидация line-рынков, сегментная калибровка. Плюс: статистическая честность. Минус: медленнее видно пользователю.
3. **Только надёжность данных.** Ретраи и health. Плюс: стабильный поток. Минус: при отсутствии edge не делает инструмент полезнее.

Пользователь выбрал **всё сразу**, поэтому дизайн объединяет три направления и добавляет модельные бэкенды. Порядок в плане: сначала сигнал/метрики/риск, затем модели и holdout, затем данные и line-рынки.

## Как это устроено

### Edge

`src/betdash/analytics/edge.py`:

```python
@dataclass(frozen=True, slots=True)
class EdgeResult:
    status: Literal["ok", "low_coverage", "stale", "no_market"]
    model_prob: float | None
    market_prob: float | None
    model_edge: float | None
    max_odds: float | None
    coverage: int
    freshness_sec: float | None


def model_edge(
    model_prob: float,
    implied_prob: float | None,
    market_prob: float | None,
    coverage: int,
    observed_at: datetime | None = None,
    *,
    now: datetime | None = None,
    max_age_sec: float = 6 * 3600,
    min_coverage: int = 2,
) -> EdgeResult: ...
```

`model_edge` — разница между моделью и девигированным рынком; `max_odds` берётся из лучшей цены для отображения, но не подменяет benchmark. При `coverage < min_coverage`, отсутствии market_prob или свежести хуже порога возвращается соответствующий статус, а не число.

Интеграция:
- `bets/signals.py::list_signals` использует `edge.model_edge` вместо `model_p − 1/odds`; `min_edge` применяется только к `ok`.
- `_render_opportunity_feed` в `app/dashboard.py` использует ту же функцию и явно показывает `status`, `coverage`, `freshness_sec`, `market_prob`.
- Risk panel и model diagnostics показывают `delta_log_loss` из `market_comparison`.

### OOF-метрики и holdout

В `analytics/calibration.py` или `tennis/evaluation.py` добавляется чистая функция `oof_performance_report(oof_rows, closing_by_event)`:
- `roi`: средняя profitability по OOF-сигналам с покрытием ≥2 и известной ценой на момент решения;
- `clv`: средний CLV только где есть закрывающий снимок;
- `max_drawdown`: по эквити OOF-сигналов;
- `delta_log_loss`: `market_log_loss − model_log_loss`, где market — девигированный консенсус;
- каждый показатель снабжается `denominator`, `data_version`, `model_version`.

Holdout: `split_oof_holdout(rows, holdout_frac=0.2)`, `fit_blend_alpha`/`fit_isotonic` обучаются на train-части, оцениваются на holdout; в метрики добавляются `holdout_log_loss`, `holdout_brier`, `holdout_denominator`.

### Риск

`BetJournal.place(..., risk_override: bool = False)` вызывает `RiskEngine.evaluate` до списания банкролла:
- состояние строится из `bets WHERE settled_at IS NULL` и `bankroll`/дневного PnL;
- адаптерное здоровье берётся из `Repository.adapter_status()`;
- `kill_switch` → исключение `RiskBlocked`, ставка не записывается;
- `skipped` → исключение, если нет `risk_override=True`; при override в `notes` добавляется причина;
- `allowed` → запись как сегодня; в строку `bets` добавляется nullable `risk_status` и `risk_reasons` (инлайн-миграция через `_ensure_*`, как в остальном проекте).

### Модели

`models/estimators.py`:

```python
BackendName = Literal["logreg", "hist_gb", "catboost", "xgboost"]


def available_backends() -> list[BackendName]: ...
def fit_backend(name: BackendName, X: list[list[float]], y: list[int]) -> Any: ...
def predict_backend(model: Any, features: dict[str, float]) -> float: ...
def compare_backends(
    rows: list[dict[str, Any]], names: list[BackendName]
) -> dict[str, dict[str, float]]: ...
```

- `logreg`: текущая `LogisticRegression(max_iter=500)`;
- `hist_gb`: `HistGradientBoostingClassifier` из sklearn, small `max_iter`/`max_leaf_nodes`, без новых зависимостей;
- `catboost`: только если optional extra установлен;текущее поведение `enable_catboost` сохраняется как forced-переключатель;
- `xgboost`: новый optional extra `xgboost = ["xgboost>=2.0"]`, `XGBClassifier` с малым числом деревьев, `eval_metric="logloss"`, без GPU;
- `auto`: перебирает доступные бэкенды на тех же walk-forward окнах, выбирает минимальный OOF log-loss при достаточном знаменателе; результат пишется в `model_runs`/checkpoint как `model_backend`, `backend_comparison`.

При отсутствии внешних библиотек `auto` выбирает `hist_gb` (или `logreg`, если sklearn недоступен/данных мало). Ни один mandatory тест не должен требовать catboost/xgboost.

### Надёжность данных и line-рынки

- В `ingest/collector.py` добавить `fetch_with_retry(adapter)`: до двух повторов с задержкой `reconnect_delay` (уже есть в winline), только на исключение/пустой результат; причины `empty_snapshot`, `fetch_error`, `retry_exhausted` попадают в `AdapterHealth.last_error`.
- line-рынки: `evaluation.py` получает `line_market_report` с разбивкой по `market`, `line`, `denominator`, `oof_brier`, `market_brier`, `delta_log_loss`; при отсутствии данных — `denominator: 0`, а не тихое отсутствие.
- Сегментная калибровка `segment_calibration_report` уже есть; подключить её к дашборду рядом с basic metrics.

## Уточнения после builder-check (решения автора)

Ответы на вопросы, которые иначе потребовали бы догадок. Все они — мои решения в рамках согласованного направления, а не новые требования к пользователю.

1. **OOF-строка.** Единого типа не вводим. `oof_performance_report` принимает список словарей с ключами `model_prob`, `actual`, `market_prob`, `odds`, `clv`, `coverage`, `event_uid`, `market`, `line`, `observed_at`, `data_version`, `model_version`. Тренер строит такие словари из своих текущих триплетов, добавляя `market="match_winner"`, `line=None`, `market_prob=market_p1`, `coverage=market_coverage`, `odds=offered_odds`. Line-рынки обрабатываются отдельным отчётом на основе `EvaluationPair`.
2. **Источник edge в CLI/UI.** Ни пересчёт консенсуса на каждый запрос, ни «последний model run». В `predictions` добавляются persistence-поля `raw_model_prob`, `market_prob`, `market_coverage`, `market_observed_at`; они заполняются в момент создания prediction. Для старых строк со значением `NULL` возвращается `status="no_market"` без числового edge. В `EdgeResult` добавляется статус `no_model`.
3. **Blend.** `predictions.model_prob` сегодня уже содержит alpha-бленд, поэтому он не пригоден для честного edge. Новое поле `raw_model_prob` хранит чистый выход модели/score-распределения до `apply_blend`; `model_prob` остаётся блендованным для совместимости и подписывается как таковой в UI.
4. **Знак `delta_log_loss`.** В новом отчёте `delta_log_loss = market_log_loss − model_log_loss`: положительное значение означает, что модель лучше рынка. Legacy `market_comparison()["delta_log_loss"]` не меняем; в UI его подписываем как `model_minus_market_log_loss`, чтобы не перевернуть интерпретацию.
5. **CLV.** Используется соглашение `backtest/engine.py`: `odds_taken × devigged_close_prob − 1`, только при покрытии ≥2 и наличии closing-снимка. Альтернатива из `backtest/clv.py` (`decision_odds / closing_odds − 1`) остаётся диагностикой, но в OOF-отчёт не попадает.
6. **Риск на пустой БД.** `RiskEngine` оставляем fail-closed как есть. В `BetJournal.place` случай `kill_switch` с единственной причиной `kill_switch_adapter_health_unknown` понижается до `skipped` с причиной `adapter_health_unknown`: новая БД без первого цикла сбора не делает журнал полностью unusable, но требует явного `risk_override=True`. Настоящий bad health (`kill_switch_adapter_health`) и аномальные коэффициенты блокируют запись независимо от override.
7. **Версии.** `data_version` — короткий SHA-256 от отсортированных ключей `(event_uid, observed_at, market, outcome, odds_decimal)` OOF-набора; `model_version` — `FEATURES_VERSION + ":" + backend_name + ":" + короткий model_run_id`. Это дешевле, чем отдельный registration таблицы, и позволяет увидеть, изменился ли набор данных/модели между отчётами.
8. **Ретраи.** Winline исключается из общего retry через атрибут `handles_own_retry = True`; общий retry после исключения/пустого ответа делает максимум два дополнительных вызова только для адаптеров без такого флага. Иначе за один poll могло бы быть до четырёх соединений с Winline.

## Что остаётся исполнителю

Точные имена функций, файлы тестов, пороги и порядок задач фиксируются в плане. Исполнитель должен соблюдать RED→GREEN для каждого изменения, не добавлять обязательные тяжёлые зависимости и не менять семантику append-only истории.
