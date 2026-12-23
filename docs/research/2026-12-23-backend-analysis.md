# Глубокий анализ модельных и вспомогательных бэкендов BetDash

Дата анализа: 2026-12-23

## Резюме

BetDash имеет шесть заявленных ML-бэкендов: `logreg`, `hist_gb`, `xgboost`, `lightgbm`, `catboost` и `tabpfn`. Реальное сравнение на локальной базе показало, что текущий maintenance-кандидат — bленд CatBoost + HistGB — лучше основных одиночных моделей по log loss, но не доказал edge над market baseline. Текущий артефакт содержит `blend_top2` из `catboost` и `hist_gb`, а edge-verdict остаётся `NO_GO`.

Практическое решение на ближайший цикл:

1. Сделать `logreg` обязательным baseline и безопасным fallback.
2. Сделать `hist_gb` обязательным встроенным GBDT-вариантом.
3. Оформить и воспроизводимо включить `catboost`; до этого не допускать CatBoost в production selection.
4. Не считать LightGBM production-ready до исправления CVE и корректной работы в текущем ROCm/Python 3.14 окружении.
5. Держать XGBoost и TabPFN как исследовательские кандидаты с отдельным holdout/A-B бенчмарком.
6. Исправить формат и загрузку model artifact: не использовать произвольный `pickle.loads` для недоверенных артефактов, перейти к backend-native/export формату и аутентифицированному sidecar.

Ниже представлены факты проекта, локальный бенчмарк, актуальные аналоги и migration matrix. Отчёт не является доказательством будущего edge или основанием для ставок.

## Методика

### Данные проекта

Актуальный trial-log maintenance из `data/checkpoints/model_trials.jsonl` содержит 2000 строк и walk-forward OOF выборку 1074 наблюдений. Свежий maintenance report создан 2026-12-23 и содержит `NO_GO` с причинами:

- `model_not_beating_market_log_loss`
- `bootstrap_ci_does_not_exclude_zero`
- `settled_clv_not_positive`

Текущий артефакт:

- `backend_type`: `blend_top2`
- компоненты: `catboost`, `hist_gb`
- `blend_weight`: `0.05`
- rows: `2000`
- peak RSS: примерно `784 MB`

Источник: `data/checkpoints/trainer_model.json`, `data/checkpoints/trainer_maintenance_report.json`, `data/checkpoints/model_trials.jsonl`.

### Реальные OOF-метрики

| Кандидат | OOF n | Brier | Log loss |
|---|---:|---:|---:|
| Logistic regression | 1074 | 0.235748845 | 0.712980523 |
| HistGradientBoosting | 1074 | 0.240207009 | 0.675858313 |
| CatBoost | 1074 | 0.238464868 | 0.673285605 |
| Blend CatBoost + HistGB | 1074 | 0.237526712 | 0.670038911 |
| XGBoost | 1074 | 0.258343693 | 0.725999085 |
| LightGBM | 0 | NaN | NaN |

Вывод: бленд и CatBoost выглядят лучше в log loss на этой выборке, но edge-verdict всё равно отрицательный. Качество проверки ограничено отсутствием доступного market baseline и положительного/значимого bootstrap-результата.

### Контролируемый синтетический smoke benchmark

Для проверки самой работоспособности бэкендов был выполнен smoke-бенчмарк на синтетических данных `make_classification`, 800 train / 200 test, 30 features:

| Backend | Fit | Predict | Brier | Log loss |
|---|---:|---:|---:|---:|
| Logistic regression | 0.005 s | 0.029 s | 0.060964 | 0.216293 |
| HistGradientBoosting | 0.069 s | 0.050 s | 0.062864 | 0.236490 |
| CatBoost | 0.298 s | 0.022 s | 0.040190 | 0.155965 |
| XGBoost 3.5.0 в изолированном temp venv | 0.510 s | 0.006 s | 0.054626 | 0.206114 |
| LightGBM | Ошибка | — | — | `librccl.so.1` missing |
| TabPFN 10.5.0 | Works with local safetensors | 400 holdout predictions | log_loss 0.561520 / Brier 0.192143 | local license accepted; 334 MB weight file |

Это smoke-тест, а не объективный tennis benchmark. Он подтверждает package/runtime ограничения: LightGBM не стартует в текущем окружении из-за недостающего ROCm shared library. TabPFN 10.5.0 загружается из локального safetensors-файла и на реальном 1600/400 split даёт 400 holdout predictions; license уже activated, дополнительный API-токен не нужен для локального inference.

### Реальный TabPFN 60-day holdout (2026-12-23)

На чекпоинте с 2000 processed rows и split 1600 train / 400 holdout:

| backend | n | log-loss | Brier | delta mean vs logreg | 95% CI |
|---|---:|---:|---:|---:|---:|
| TabPFN | 400 | 0.561520 | 0.192143 | +0.019750 | [-0.006970, 0.045587] |
| LogReg | 400 | 0.581293 | 0.199416 | 0 | - |
| CatBoost | 400 | 0.583390 | 0.198479 | -0.001994 | [-0.024002, 0.022709] |
| Blend | 400 | 0.575418 | 0.195866 | +0.005922 | [-0.005366, 0.018877] |
| HistGB | 400 | 0.598719 | 0.205934 | -0.017194 | [-0.039127, 0.007296] |
| XGBoost | 400 | 0.627710 | 0.217672 | -0.046260 | [-0.086311, -0.007202] |
| LightGBM | 400 | 0.630590 | 0.220856 | -0.049145 | [-0.079337, -0.017688] |

TabPFN показал лучший point estimate, но 95% bootstrap CI пересекает ноль. Поэтому project gate оставляет TabPFN disabled. Для включения нужна positive CI (`ci_lo > 0`) и отдельное прохождение market/CLV edge gates.

Техническая проблема отсутствия TabPFN в прежних A/B была исправлена: `ab_backends.build_report` теперь передаёт `TABPFN_MODEL_PATH`/`TABPFN_MODEL_VERSION` в `collect_backend_holdout`, а TabPFN ставится первым в mixed backend list для обхода AMD native-library load conflict.

## Текущий ML-контур

Основной реестр находится в `src/betdash/models/estimators.py`.

- `logreg`: обязательный sklearn Pipeline `StandardScaler + LogisticRegression(max_iter=1000)`.
- `hist_gb`: обязательный `HistGradientBoostingClassifier`.
- `xgboost`: optional package, lazy import, CPU fallback после исключения от initial CUDA/device settings.
- `lightgbm`: optional package, initial `device="cuda"`, затем fallback без device после исключения.
- `catboost`: реализован и участвует в OOF/comparison/tuning, но не объявлен как project dependency/extra.
- `tabpfn`: reference-only; explicit request нужен для production, auto comparison исключает его.

Реестровая функция `available_backends()` проверяет наличие package spec, но не факт успешной загрузки native binary или фактического fit. Поэтому `find_spec()` недостаточен как production readiness gate.

### Найденные дефекты

1. **CatBoost реализован, но не распознаётся в production prediction type.**
   `Trainer._predict_with_model()` перечисляет `logreg`, `hist_gb`, `xgboost`, `lightgbm`, `tabpfn`, но не `catboost`. В production это может дать fallback `0.5` для CatBoost-модели. См. `src/betdash/models/trainer.py::_predict_with_model`.

2. **CatBoost отсутствует в `pyproject.toml` и lock-файле.**
   Код считает его доступным, но чистое окружение не установит его автоматически. Это объясняет расхождение локального и CI/runtime selection.

3. **XGBoost отсутствует в рабочем окружении в актуальном состоянии анализа.**
   В результате он может быть исключён из реального сравнения, хотя в коде и tuning grid заявлен.

4. **LightGBM не воспроизводим в текущем Python/ROCm окружении.**
   Synthetic smoke заканчивается ошибкой загрузки `librccl.so.1`, поэтому library не может считаться готовой к hot/maintenance worker.

5. **TabPFN не включать в production auto-backend до положительного CI gate.**
   Он требует license acceptance/возможного скачивания weights, GPU-предпочтение и может зависать при inference. В проекте уже есть защитное правило для CUDA/CPU артефакта, но это не устраняет licensing и unattended-работу.

6. **Model artifact использует `pickle.loads`.**
   Python docs формально указывают, что pickle не безопасен для недоверенных данных. Даже SHA-256 sidecar не является подписью; аутентификация отсутствует.

## Альтернативы бэкендам

### Актуальные кандидаты

| Backend | Когда применять | Плюсы | Ограничения для BetDash |
|---|---|---|---|
| Logistic regression | Mandatory baseline/fallback | Fast, small artifact, interpretable coefficients, stable | Может проигрывать nonlinear interactions и regime shifts |
| HistGradientBoosting | Mandatory built-in tree candidate | No native GPU dependency, Python 3.14, native missing/categorical support, calibrated probabilities via API | Для малых выборок может быть хуже CatBoost |
| CatBoost | Primary candidate after runtime/prediction fix | Strong ordered boosting, categorical support, CPython 3.14 wheels, native probability API | Dependency absent, package extra absent, package sizes and long fit need limits |
| XGBoost 3.5.0 | Optional challenger | Mature, fast, strong ecosystem, JSON/UBJSON model format, Python ≥3.12 with 3.14 wheels | Current env does not have it; GPU settings can hide CPU fit failures; native/ROCm package interactions |
| LightGBM 4.7.0 | Not recommended until CVE/fix status and runtime proof | Fast on large tabular datasets, memory controls, Python 3.14 classifier | CVE GHSA-fhjh-xqqj-cjf5/CVE-2026-92786 has no patched version, current ROCm smoke fails |
| TabPFN 10.5.0 | Research-only / AB benchmark | Foundation model, probabilities, strong small-tabular potential | Non-commercial model weights, license acceptance, GPU/weight download, fit/predict latency and hang risk |
| InterpretML EBM 0.7.8 | Optional glassbox backend | Interpretable additive terms and pairwise interactions, predicts probabilities | More training cost than a fast tree baseline, needs actual tennis holdout validation |
| NGBoost 0.7.0 | Probabilistic research candidate | Proper probabilistic distributions/scoring | Python package metadata stops before 3.15, less proven fit in this project, no direct incumbent benchmark |

### Что не включать в ближайший production-контур

- **AutoGluon:** на момент проверки packaging не совместим с проектным Python 3.14 (`Python <3.14` у tabular package), heavy dependency footprint, избыточно для 24/7 worker.
- **TabPFN Cloud API:** нарушает scope/local-only и потенциально отправляет данные внешнему сервису.
- **LightGBM:** пока CVE не имеет фиксирующей версии и package не проходит локальный smoke.
- **Unsupervised deep models / neural-tabular frameworks:** требуют больше данных и compute, усложняют 24/7 calibration, и не дают доказанного edge на маленькой разбросанной выборке.

Источники актуальных package pages:

- XGBoost 3.5.0: https://pypi.org/project/xgboost/
- XGBoost release: https://github.com/dmlc/xgboost/releases/tag/v3.5.0
- CatBoost 1.2.10: https://pypi.org/project/catboost/1.2.10/
- CatBoost release: https://github.com/catboost/catboost/releases/tag/v1.2.10
- LightGBM 4.7.0: https://pypi.org/project/lightgbm/4.7.0/
- scikit-learn 1.10.0: https://pypi.org/project/scikit-learn/1.10.0/
- TabPFN 10.5.0: https://pypi.org/project/tabpfn/
- EBM 0.7.8: https://pypi.org/project/interpret/0.7.8/
- NGBoost 0.7.0: https://pypi.org/project/ngboost/0.7.0/

## Анализ CVE и package risk

### CVE-2026-92786 / GHSA-fhjh-xqqj-cjf5: LightGBM

GitHub Advisory и pip-audit признают LightGBM <=4.7.0 затронутым. Уязвимость связана с crafted text models и out-of-bounds write во время SHAP/feature contribution computation. Patched versions на момент анализа отсутствуют.

Дополнительная проверка: upstream issue #7357 подтверждает, что текстовый загрузчик не валидирует значения child/split индексов. PR #7366 открыт с проверками при загрузке модели; PR #7587 открыт как дополнительная hardening-проверка. Ни один не выпущен в релизе. Не следует ждать фикса как уже доступного patch: в production пакет остаётся affected до появления нового release.

Источники:

- https://github.com/advisories/GHSA-fhjh-xqqj-cjf5
- https://nvd.nist.gov/vuln/detail/CVE-2026-92786
- https://github.com/lightgbm-org/LightGBM/issues/7357
- https://github.com/lightgbm-org/LightGBM/pull/7366
- https://github.com/lightgbm-org/LightGBM/pull/7587

Для BetDash риск оценивается как отдельный supply-chain/trust risk: проект сейчас не загружает внешние text model, не запускает SHAP на LightGBM artifact и использует binary package в локальном контуре. Но package всё равно остаётся установленным и запускаемым; SHAP/LightGBM text parsing не должен становиться публичным API до появления patched package.

Решение: удалить `lightgbm` extra из production set или оставить неустановленным до появления фиксирующей версии. Не маскировать CVE через `pip-audit ignore` как permanent green gate.

### CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9: Pillow

GitHub Advisory признаёт Pillow <=13.0.0 затронутым. Причина — `INT32_MIN / -1` в ImageMath на crafted mode-I TIFF и hardware exception/SIGFPE. Статус upstream искажён между NVD/GHSA и опубликованным PyPI-релизом: advisory заявляет фиксирующую 13.1.0, а PR #10641 уже слит и содержит проверку особого случая. На момент анализа пакет 13.1.0 ещё не опубликован в PyPI/GitHub releases, поэтому фиксирующая версия фактически недоступна для обычной установки.

Источники:

- https://github.com/advisories/GHSA-rr9w-vmjp-9cg9
- https://nvd.nist.gov/vuln/detail/CVE-2026-137940
- https://github.com/python-pillow/Pillow/pull/10641

Для BetDash достигаемые пути ограничены:

- tray icon создаёт локальный in-memory `RGBA/RGB` image;
- `PIL.Image.open(asset)` может открывать только локальный asset tray (`src/betdash/app/tray.py`);
- приложение не принимает пользовательские TIFF или вызывает Pillow `ImageMath`;
- API/dashboard не принимают произвольные изображения.

Поэтому риск ниже, чем для LightGBM, но CVE нельзя считать исправленным просто downgrade/ignore. До опубликования 13.1.0 оставлять Pillow 13.0.0 в tray-only контуре, запретить external image/TIFF ingestion и вызовы `ImageMath`, затем повторно прогнать audit после upstream release.

### Unsafe model artifact

Python `pickle` формально не подходит для недоверенных данных: https://docs.python.org/3/library/pickle.html#security-considerations

Текущий SHA-256 sidecar предотвращает случайное повреждение и сверяет payload digest, но не подпись. Если локальный атакующий может заменить оба `.pkl` и `.json`, digest не является trust boundary.

## Рекомендуемая целевая архитектура

### Mandatory package stack

- `scikit-learn`: обязательный baseline `LogisticRegression` и `HistGradientBoostingClassifier`.
- `catboost>=1.2.10`: optional extra только после исправления project integration/prediction bug.
- `xgboost>=3.5.0`: optional extra for challenger A/B, с pin и clean venv test.
- `tabpfn`: reference/research extra только с explicit opt-in и license acceptance.
- `lightgbm`: remove or quarantine until upstream has a patched release and an ROCm/Python 3.14 proof run.

### Backend contract

Расширить единый контракт:

- `available_backends()` должен проверять package import plus fit smoke, а не только `find_spec()`.
- Все backend names должны быть разрешены `_predict_with_model`, включая `catboost`.
- При ошибке fit/predict backend исключается из candidates и не считается model-ready.
- Для CUDA-capable libraries separate resolution должен иметь явный CPU/CUDA matrix и одинаковый retry policy для fit и predict.
- Backend selection должен выдавать отдельный `selected`, `fallback_reason`, `n`, `brier`, `log_loss`, `fit_errors` и holdout verdict.

### CatBoost migration gate

Не включать CatBoost до одновременного выполнения всех пунктов:

1. Добавить `catboost>=1.2.10` в declared extras and `uv.lock`.
2. Добавить `catboost` в `_predict_with_model` и native feature-importance handling.
3. Добавить чистый test `fit_backend("catboost") -> predict_backend` и production fit/predict round-trip.
4. Запретить silent fallback к 0.5 при ошибке или неизвестном backend type.
5. Повторить temporal backtest и holdout; не переносить OOF winner в production без market baseline/NO_GO gate.

### Model artifact migration

Предлагаемый формат:

- JSON sidecar с schema version, backend type, versions всех package dependencies, feature schema, rows digest, training/holdout windows, model metric and payload signature.
- `HistGB/logreg`: native sklearn export or isolated `skops` format, после проверки signed/trusted source policy.
- `CatBoost`: CatBoost `.cbm` or JSON format.
- `XGBoost`: XGBoost JSON format.
- `blend_top2`: JSON manifest с двумя verified child artifacts and fixed blend weight; не один monolithic pickle.
- `TabPFN`: weighted checkpoint/version artifact and license declaration; no implicit online download in worker.

Не использовать произвольный `pickle.loads` для артефактов вне локального доверенного maintenance-created set. Для межпроцессной передачи необходимый trust boundary: artifact HMAC/signature или полная подпись, а не один digest sidecar.

## Оценка по критериям BetDash

| Критерий | Logreg | HistGB | CatBoost | XGBoost | LightGBM | TabPFN | EBM |
|---|---|---|---|---|---|---|---|
| Python 3.14 | Да | Да | Да | Да | Да | Да | Да |
| Hot-path fit/predict | Легко | Легко | Средне | Средне | Средне | Heavy | Medium |
| Current package risk | Low | Low | Low-native package, missing dependency declaration | No currently installed package | CVE/ROCm fail | License/GPU | Low |
| Artifact portability | sklearn/joblib or skops | sklearn/joblib or skops | CBM/JSON | JSON/UBJSON | native model format | custom/license | JSON/model format |
| Interpretable | Да | Partial | Partial | Partial | Partial | Low | High |
| Best local evidence | baseline | 0.675858 OOF log loss | 0.673286 OOF; 0.155965 synthetic | 0.725999 OOF; 0.206114 synthetic | 0 OOF; runtime fail | excluded/license | No local result |
| Production readiness now | Да | Да | No, until 2 code fixes | No, not installed | No | Research only | Research only |

## Решение на ближайший цикл

1. Production baseline: `logreg + hist_gb`.
2. Challenger: CatBoost 1.2.10 после dependency, prediction и artifact fixes.
3. XGBoost: установить из declared extra в отдельный benchmark env и пройти identical temporal holdout.
4. LightGBM: отключить; повторно включить только после upstream fix и real Python 3.14/ROCm proof.
5. TabPFN: reference-only и non-commercial license check; не включать в unattended auto-selection.
6. EBM: отдельный glassbox candidate для interpretability; не заменяет numeric edge gate.
7. NGBoost: optional future experiment для distribution-based losses, без production promise.

## Open questions

- Есть ли достаточно уникальных settled matches для stable backend comparison после учёта match-clustering и 4h embargo?
- Каков минимальный OOF n для принятия backend? В проекте уже есть threshold `>=500` тренировки и отдельные backend min samples; это нужно сравнить с confidence/bootstrap шириной.
- Сможет ли CatBoost использовать native categorical fields вместо one-hot/numeric feature matrix, после чего изменится качество?
- Где проводить external artifact signature и какие процессы имеют право писать model artifact?
- Will upstream Pillow/LightGBM CVE remain no-fix in next package versions, or will fixed packages appear?

## Источники

- GitHub Advisory: https://github.com/advisories/GHSA-fhjh-xqqj-cjf5
- NVD: https://nvd.nist.gov/vuln/detail/CVE-2026-92786
- LightGBM: https://github.com/lightgbm-org/LightGBM/issues/7357
- Pillow Advisory: https://github.com/advisories/GHSA-rr9w-vmjp-9cg9
- NVD: https://nvd.nist.gov/vuln/detail/CVE-2026-137940
- Python pickle security: https://docs.python.org/3/library/pickle.html#security-considerations
- XGBoost docs: https://xgboost.readthedocs.io/en/stable/
- XGBoost model serialization: https://xgboost.readthedocs.io/en/stable/tutorials/saving_model.html
- CatBoost classifier docs: https://catboost.ai/docs/en/concepts/python-reference_catboostclassifier.html
- scikit-learn HGB: https://scikit-learn.org/stable/modules/generated/sklearn.ensemble.HistGradientBoostingClassifier.html
- scikit-learn calibration: https://scikit-learn.org/stable/modules/calibration.html
- TabPFN docs/license: https://docs.priorlabs.ai/models
- InterpretML EBM: https://interpret.ml/docs/ebm.html
- NGBoost: https://stanfordmlgroup.github.io/ngboost/intro.html
