# SofaScore live fallback design

- Дата: 2026-11-29
- Статус: одобрено стоящим разрешением «продолжай улучшать проект»

## Intent

Live scoreboard показывает «Live-матчи сейчас недоступны», хотя публичный endpoint SofaScore отвечает. Нужно, чтобы дашборд показывал живые матчи без ключей и новых Python-зависимостей.

## Evidence

- `GET https://api.sofascore.com/api/v1/sport/tennis/events/live` через `curl` возвращает 200 и события.
- тот же URL через `urllib.request.urlopen` возвращает 403 Varnish — даже с пользовательским агентом и браузерными заголовками.
- значит ошибка не в парсинге, а в транспорте; текущий клиент молча возвращает `[]`.

## Approaches

1. Добавить `curl_cffi`/`requests` — отвергнуто: новые зависимости, несовместимо с локальным профилем проекта.
2. Изменить только заголовки `urlopen` — отвергнуто: проверено, 403 сохраняется.
3. Добавить fallback на системный `curl` через `subprocess` без shell, с таймаутом и теми же парсерами. **Выбрано**: ноль новых Python-зависимостей, существующие тесты и кэш сохраняются, корректный отказ при отсутствии curl.

## Design

- `_CurlResponse`: контекстный менеджер с `read()`, совместимый с текущим вызовом `opener(url, timeout=...)`.
- `_curl_opener(url, timeout=...)` вызывает `curl --fail --silent --show-error --max-time`.
- `fetch_live_events` и `fetch_live_events_cached` при падении стандартного opener'а пробуют curl только если использовался базовый `urlopen`; пользовательские opener'ы в тестах остаются изолированными.
- Всё остальное: `_row`, TTL, last-good fallback, форматирование дашборда — без изменений.

## Constraints

- Python >=3.12,<3.13.
- Никаких новых runtime-зависимостей и сетевых ключей.
- Никаких изменений `odds_snapshots`, модели, `FEATURES_VERSION` и GitHub.
- Полный pytest зелёный, TDD.

## Verification

- `pytest tests/live/test_sofascore.py -q`
- полный `pytest -q`
- ручной smoke: живые матчи отображаются в дашборде.
