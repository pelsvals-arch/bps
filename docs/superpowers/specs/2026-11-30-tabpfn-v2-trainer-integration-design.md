# TabPFN v2 в Trainer: опциональный experiment backend

- Дата: 2026-11-30
- Статус: предложено пользователю фразой «делай»; ожидает approval после design doc

## Intent

После успешного smoke-test TabPFN v2 на локальном AMD GPU (Radeon RX 6800 XT,
gfx1030, ROCm 10.2.0) и выбора Option 1 в пост-исследовательском brainstorming,
цель — подготовить минимальную и безопасную интеграцию TabPFN v2 в существующий
конвейер `Trainer` как опциональный experiment backend для предсказания победителя
матча.

## Что уже есть в проекте

- `src/betdash/models/trainer.py`: `Trainer` с инкрементальным checkpoint,
  Elo/Glicko рейтингами, `_collect_new_rows`, `_fit_model`,
  `_predict_with_model`, `_walk_forward_oof_rows`, `_build_metrics`,
  `_generate_predictions`.
- `src/betdash/models/features.py`: `build_features` с pre-start данными,
  market consensus, form/rest/h2h, Sackmann-признаки.
- `src/betdash/analytics/calibration.py`: isotonic calibration, blend,
  market comparison.
- `src/betdash/config.py`: текущий default — CatBoost off, LogReg fallback.
- `src/betdash/tennis/`: score-рынки, не табличная foundation model.

## Approaches

1. Полная production-интеграция TabPFN v2 в `Trainer` сразу — отвергнуто как
   рискованная: слишком много поведения (checkpoint, calibration, walk-forward,
   latency) придётся менять одновременно.
2. **Интеграция TabPFN v2 в Trainer как optional experiment backend** — выбрано.
3. Отдельный comparison runner без изменения Trainer — альтернатива, но не primary.
4. Ансамбль CatBoost + TabPFN v2 — только после proof on walk-forward.

## Goals

- Включать TabPFN v2 через отдельний флаг/настройку без изменения default-поведения.
- Сохранять CatBoost/LogReg как стабильный baseline.
- Переиспользовать существующие walk-forward, OOF metrics, isotonic calibration и
  market blend.
- Оставить score-рынки (`total_points`, `total_games`, handicap) вне табличной
  foundation model.

## Non-goals

- Не интегрировать TabPFN 3.5 в этот дизайн: нужен PriorLabs key, license research-only.
- Не заменять CatBoost по умолчанию.
- Не менять feature set без отдельного теста.
- Не добавлять автоматический deployment/прогноз в production без отдельного
  решения.

## Constraints

- Python 3.12–3.14, sklearn + optional CatBoost.
- GPU: AMD RX 6800 XT, gfx1030, ROCm 10.2.0; torch ROCm wheel 2.13.0+rocm10.0.0;
  `torch.cuda.is_available() == True`, HIP 7.15.26333.
- API TabPFN v2: `TabPFNClassifier.create_default_for_version(ModelVersion.V2, device=...)`,
  sklearn-like `fit` / `predict_proba`.
- Default download в smoke-test падал; модель пришлось указывать явно через
  `model_path`; design должен учитывать explicit path/cache.
- Текущий `Trainer` ожидает sklearn-like classifier и инкрементальную логику;
  fallback на LogReg должен сохраниться.

## Design

- Добавить опциональный флаг/настройку backend, например `enable_tabpfn_v2: bool = False`,
  либо отдельный selector, не ломая `enable_catboost`.
- В `_fit_model` при включённом TabPFN v2 создавать `TabPFNClassifier` с:
  - `ModelVersion.V2`;
  - device: `cuda` если `torch.cuda.is_available()`, иначе `cpu`;
  - explicit model path (env/setting/checkpoint) или корректный cache.
- Оставить fallback: CatBoost → LogReg; TabPFN v2 — только opt-in.
- Предсказания TabPFN v2 использовать через `predict_proba`, затем существующую
  постобработку: argmax, OOF metrics, isotonic calibration, blend с market prior.
- Walk-forward: для каждого fold fit на training rows и predict на test rows; compare
  log-loss / Brier / hit rate; после появления размеченных данных — полноценный
  сравнительный run.
- Checkpoint: design decision — пока не усложнять; при opt-in backend можно
  использовать прямой fit по фолду или через существующий Trainer flow, чтобы не
  менять инкрементальную semantics.

## Verification

- Smoke test TabPFN v2 уже пройден локально (GPU/ROCm, accuracy 0.85).
- Unit/integration tests Trainer после интеграции.
- `pytest`, lint, typecheck.
- Walk-forward сравнение возможно только после загрузки размеченных данных.

---

**Статус:** design doc создан, код не начинается без approval.
