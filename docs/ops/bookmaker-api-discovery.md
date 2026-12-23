# Bookmaker API discovery (local, one-time)

This is a **developer R&D workflow** for inspecting public bookmaker endpoints
when an adapter breaks or a new source needs to be understood.

It is **not** a runtime data source. The collector runtime stays on direct
HTTP/WS adapters (`JsonFamilyAdapter`, `MarathonAdapter`, `WinlineAdapter`)
that write append-only snapshots to SQLite.

Project constraints still apply: local-only, no paid APIs, no automated staking,
no login/captcha/payment flows, pre-match tennis research only.

## What to capture

For one bookmaker and one real event, capture enough to answer:

- request: URL, method, query params, required non-secret headers;
- response: status, content type, payload shape;
- mapping: participant names/ids, market code, outcome side, odds value, line,
  start time, live/pre-match flag;
- transport: plain JSON/XHR, SSR HTML, WebSocket, or SSE.

Compare the captured sample with the current adapter output for the same event
before changing code.

## Preferred path: browser DevTools + HAR

Use this first. It is free, local, and usually enough for Pari/Fonbet/Bettery
and Marathon.

1. Open a clean browser profile (normal browser is enough; anti-detect is not
   required for these public pages).
2. Open DevTools → Network. Enable "Preserve log".
3. Open the bookmaker tennis line/pre-match page and navigate to one concrete
   match.
4. Filter to `Fetch/XHR` (and `WS` for Winline). Reproduce the line update.
5. Export HAR (`Export HAR...`).
6. Summarize it locally:

```bash
python scripts/har_summary.py captures/pari.har
python scripts/har_summary.py captures/winline.har --filter winline --limit 100
```

7. Save only the minimal useful sample as a test fixture (redacted). Do not
   commit raw HAR files.

## When to use HTTP Toolkit

Use [HTTP Toolkit](https://httptoolkit.com/) when DevTools is awkward, when a
site makes network inspection inconvenient, or when you need a clearer WS/SSE
view. It can launch an isolated browser and show REST/WebSocket/SSE traffic.

Keep captures local and redact secrets before sharing.

## Optional: scripted browser capture

For cases where HAR is inconvenient (especially WebSocket frames), use the
optional capture script. It requires an optional browser engine and is for
manual discovery only.

```bash
.venv/bin/pip install -e '.[discovery]'   # installs patchright
python scripts/browser_capture.py --url https://winline.ru/ --out captures/winline.jsonl
```

Then open the target page manually in the launched browser, reproduce the
needed requests, and press Enter in the terminal to stop recording. The JSONL
contains redacted request/response/WS metadata and small relevant bodies.

Engines:

- `patchright` (default, recommended): Chromium-based Playwright fork
  (project `discovery` extra; install Chromium with
  `.venv/bin/patchright install chromium`).
- `playwright`: plain Playwright, if installed.
- `camoucat` (new name of `camoufox` since 0.5.10): Firefox-based anti-detect
  engine, only if plain capture is blocked; run with the scraping venv:
  `~/.venvs/betdash-scraping/bin/python scripts/browser_capture.py --engine camoucat ...`.
- `camoufox`: legacy pre-0.5.10 package API, kept for compatibility.

See `docs/ops/tools-venv.md` for the scraping tool venv and optional
`curl-cffi` / direct WebSocket workflow.

## Bookmaker notes

- **Pari / Fonbet / Bettery** (`src/betdash/adapters/json_family.py`): public
  JSON line. Look for `/urls.json?hash=` then `/events/list?lang=ru&version=...&scopeMarket=...`.
  Check `customFactors` / factor ids and event sport/participant fields.
- **Marathon** (`src/betdash/adapters/marathon.py`): prefers JSON endpoint
  `/eag/event-line/api/v1/main/sports/events` (`X-PAN-*` headers) and falls
  back to SSR HTML.
- **Winline** (`src/betdash/adapters/winline.py`): public WebSocket feed.
  Capture WS URL, init messages (`lang`, `ru`, `data`, `WINLINE`, `getdate`),
  and raw binary frames. HAR may not preserve useful binary WS payloads; prefer
  `browser_capture.py` or save raw frame bytes as a fixture.

## Turning capture into code

1. Pick one upcoming tennis event visible in the current adapter.
2. Record one candidate endpoint/frame sample and one current-adapter snapshot.
3. Compare participant mapping, market codes, odds values, timestamps.
4. If stable, update the adapter and add/refresh a minimal fixture test.
5. Run quality gates before committing:

```bash
make lint
make format
make typecheck
make test
```

## Safety and hygiene

- Never use logged-in sessions, account data, captcha bypass, or payment flows.
- Raw captures may contain cookies/tokens/local identifiers. Redact before
  sharing and do not commit raw `.har`/JSONL captures.
- Keep only the smallest sanitized fixture needed for a regression test.
- Do not add browser capture to collector runtime or default dependencies.

## References

- `docs/research/2026-11-27-collector-endpoint-spike.md`
- `docs/flashscore-repositories-2026-11-29.md`
- `src/betdash/adapters/base.py`
