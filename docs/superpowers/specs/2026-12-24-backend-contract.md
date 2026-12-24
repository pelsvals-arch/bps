# Backend contract: honest readiness, failures and artifact integrity

Дата: 2026-12-24
Основа: `docs/research/2026-12-23-backend-analysis.md`, `docs/ops/model-backends.md`, HEAD `b67ab5d` (PR 9).

## Контекст и цель

PR 9 закрыл два пункта анализа (CatBoost в extras и в `_predict_with_model`), но контракт бэкендов остался нечестным: `find_spec` приравнивается к готовности, ошибки fit/predict гасятся тихим `continue` или подменой на `0.5`, `auto` допускает LightGBM с известным CVE и сломанным ROCm-стеком, а sidecar SHA-256 не аутентифицирует артефакт.

Цель: сделать отказы бэкендов явными и наблюдаемыми, зафиксировать политику авто-отбора в коде, добавить локальную подпись артефакта и проверку версий пакетов — без смены публичного API, без переобучения и без изменения NO_GO/gate-политики edge.

## Решения

1. **Готовность != наличие пакета.** `available_backends(*, smoke=True)` для optional-бэкендов (`xgboost`, `catboost`, `lightgbm`) требует успешного fit+predict smoke на крошечной матрице; `tabpfn` в smoke-режиме не запускается (тяжёлые веса/лицензия/GPU-риск) и остаётся research-only. Результат кэшируется по набору `find_spec`; `backend_probe_report()` отдаёт причины отказов. `fit_backend` проверяет только импорт (`smoke=False`), поэтому явные research-запросы (`MODEL_BACKEND=tabpfn`, `scripts/ab_backends.py`) продолжают работать.
2. **Политика `auto`:** `AUTO_BACKEND_CANDIDATES = ("logreg", "hist_gb", "catboost")`. LightGBM исключён до upstream-фикса CVE-2026-92786 и ROCm-proof; XGBoost и TabPFN остаются исследовательскими кандидатами с отдельным A/B. Явно заданный `MODEL_BACKEND` не ограничен политикой.
3. **CUDA→CPU retry только на ошибки устройства.** В `fit_backend` для `xgboost`/`lightgbm` повтор без `device="cuda"` допускается только при recognition device/CUDA/ROCm/librccl/NCCL в тексте ошибки; остальные исключения пробрасываются сразу. `predict_backend` поднимает `BackendPredictionError` при нефинитном или внедиапазонном probability.
4. **Никакой тихой подмены на `0.5`.** `Trainer._predict_with_model` поднимает `BackendPredictionError` при пустой/неизвестной модели, пустом `blend_top2`, отсутствующих полях или ошибке `predict_backend`. Легитимные `constant` и `blend_top2` сохраняют поведение. Три точки вызова обрабатывают отказ явно: OOF/diagnostic логируют ERROR и пропускают строку; `predict_today` переключается на Elo/Glicko-fallback с `reason_model={"type": "elo_glicko_fallback", "error": ...}` и `model=None` (чтобы не применять market blend к fallback-оценке).
5. **Наблюдаемый отбор.** `collect_backend_oof`, `collect_backend_holdout`, `compare_backends` принимают `errors: dict[str, str] | None` и пишут туда короткую причину отказа вместо `logger.debug` + `continue`; при ошибке predictHuardown для бэкенда очищается, чтобы не смешивать частичные и полные OOF. `backend_selection` дополняется `fallback_reason: str | None` и `fit_errors: dict[str, str]`; бэкенд с `fit_errors` исключается из `scored` и из `blend_top_two`. При полном провале кандидатов `_fit_model` возвращает `None`, а не притворяется `logreg`, и пишет `fallback_reason="all_candidates_failed"`.
6. **Аутентификация артефакта.** Формат поднимается до `ARTIFACT_FORMAT=2`: sidecar получает `schema_version`, `backend_versions` и HMAC-SHA256 (`signature_hmac`) поверх канонического sidecar + payload. Ключ: `BETDASH_ARTIFACT_HMAC_KEY` либо `checkpoint_dir/.artifact_hmac.key` (0600, создаётся при записи). Загрузка формата 2 без ключа или с неверной подписью отказывается; `backend_type` ограничен известным множеством, при несовпадении `backend_versions` с установленными пакетами загрузка отказывается. Формат 1 (существующий рабочий артефакт) принимается как legacy по `payload_sha256`, при следующей записи переходит на формат 2.

## Ограничения и честная граница доверия

- HMAC-ключ в том же `checkpoint_dir`, что и артефакт, связывает payload с sidecar и защищает от случайной порчи/подмены одного файла и копирования артефакта в другой каталог, но **не** является защитой от атакующего с правом записи в каталог чекпоинтов. Для полной границы доверия ключ должен задаваться извне через `BETDASH_ARTIFACT_HMAC_KEY` (хранится вне каталога) или ОС-хранилищем.
- Полная миграция на backend-native форматы (`.cbm`/JSON/skops) остаётся отдельным проектом: сейчас сохраняется pickle ради совместимости с 24/7 worker.
- NO_GO/gate edge, калибровка, метрики и публичный API CLI/API/dashboard не меняются.

## Проверка

- Тесты контракта в `tests/models/test_estimators.py`, `test_backend_selection.py`, `test_trainer.py`, `test_model_artifact.py`, `test_trainer_artifact.py`.
- `make lint`, `make format-check`, `make typecheck`, `make test`, `make audit`, `python -m betdash.app doctor`.
- Проверка реального smoke-отчёта бэкендов на текущем окружении без записи в production-артефакт.
