# Non-project tool venv

Some local tools pin older transitive dependencies that conflict with the
project's runtime stack. They are kept in a separate venv so the project venv
stays `pip check`-clean.

- Location: `~/.venvs/betdash-tools`
- Interpreter: `~/.venvs/betdash-tools/bin/python`
- Packages (as of 2026-12-21):
  - `tabpfn-client==0.11.5`
  - `browser-use==1.0.12`
  - `browser-harness==0.1.16`

The project code does not import `tabpfn_client`, `browser_use` or
`browser_harness`; `tabpfn` (the model backend) remains installed in the project
venv.

## Use

```bash
~/.venvs/betdash-tools/bin/python -c "import browser_use"
~/.venvs/betdash-tools/bin/browser-use --help 2>/dev/null || true
```

## Recreate

```bash
uv venv ~/.venvs/betdash-tools --python 3.14
uv pip install --python ~/.venvs/betdash-tools/bin/python \
  "tabpfn-client==0.11.5" "browser-use==1.0.12" "browser-harness==0.1.16"
uv pip check --python ~/.venvs/betdash-tools/bin/python
```

`browser-use` may additionally need a Playwright browser download
(`~/.venvs/betdash-tools/bin/playwright install` if the package exposes it).

## Scraping / anti-bot venv

Browser-session and live-scraping tools for bookmaker API discovery and
low-latency data access live in a separate venv so their transitive pins do not
touch the project runtime or the tool venv above.

- Location: `~/.venvs/betdash-scraping`
- Interpreter: `~/.venvs/betdash-scraping/bin/python`
- Packages (as of 2026-12-22):
  - `curl-cffi==0.17.1` — HTTP/TLS (JA3/JA4) browser impersonation for direct XHR/JSON polling
  - `camoucat[geoip]==0.5.12` — Firefox-based anti-detect browser (former `camoufox`; browser fetched with `python -m camoucat fetch`)
  - `zendriver==0.20.1` — lightweight async Chrome CDP automation
  - `seleniumbase==4.60.4` — CDP Mode / Turnstile-capable browser automation (used only for discovery/session capture)
- `patchright==1.64.4` is installed in the project venv through the `discovery` extra
  (`uv pip install --python .venv/bin/python patchright`); its Chromium is installed with
  `.venv/bin/patchright install chromium`. `curl-cffi` is also available in `.venv`
  for local experiments, but keep durable runtime dependencies declared in `pyproject.toml`.
- Ready as a one-time session/token capture stack with `scripts/browser_capture.py`:
  `--engine patchright` (project venv) or `--engine camoucat` (scraping venv).
- Node-only options (`got-scraping`, `impit`, `ws`) are intentionally not installed for
  this Python-only project; `curl-cffi` and the already-present `websockets` cover the
  equivalent HTTP/WS paths. Paid cloud scraping APIs (Scrapfly, ZenRows, Bright Data) are
  not installed to stay within the local-only / no-paid-APIs constraint.

```bash
uv pip check --python ~/.venvs/betdash-scraping/bin/python
~/.venvs/betdash-scraping/bin/python -c "import curl_cffi, camoucat, zendriver, seleniumbase"
```

## Project venv check

```bash
uv run pip check   # No broken requirements found.
uv run pip-audit   # No known vulnerabilities found.
```
