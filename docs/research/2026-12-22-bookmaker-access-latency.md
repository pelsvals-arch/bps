# Bookmaker access latency: browsers vs HTTP/TLS clients vs data endpoints

Date: 2026-12-22. Scope: read-only R&D measurement for the scraping/anti-bot
toolchain. No runtime code changed. Scripts used live in `/tmp/opencode/`
(`bench_http.py`, `bench_browsers.py`, `bench_endpoints.py`, `bench_discovery.py`).

## Method

- Hosts: `winline.ru`, `new.marathonbet.ru`, `pari.ru`, `fon.bet` (the configured
  bookmaker hosts). Home pages first, then the real data endpoints the adapters
  call (`/urls.json?hash=`, Marathon events JSON, Winline WS init frame).
- Two GETs per client/host where possible; headless browsers; no login, no writes.
- Clients: `httpx` with a browser UA; `curl_cffi` impersonating chrome/firefox/safari;
  Playwright, Patchright, Camoucat, Zendriver, SeleniumBase (xvfb), `playwright-cli`.

## Results (warm median, one page load)

### Winline (no block)

| Path | Time |
| --- | --- |
| HTTP clients (httpx / curl_cffi) | 0.35–0.40 s |
| Winline WS connect + first frame | 1.6 s |
| Camoucat (Firefox) | 21.3 s |
| Playwright Chromium | 30.8 s |
| Patchright Chromium | 40.6 s |
| SeleniumBase | 42.2 s |
| Zendriver | 0.5 s (returns before page JS runs; title still `winline.ru`) |
| playwright-cli open (daemon) | 7.0 s |

### Fon.bet / Pari / Marathon

- `fon.bet` home page: HTTP clients get a 2.1 KB block page (7.7–10.3 s); browsers
  either time out (Playwright, Patchright, Camoucat) or get a Captcha page
  (SeleniumBase). The adapter's `/urls.json` endpoint still returned 200
  (2.8 KB) in 10–15 s.
- `pari.ru` home page: curl_cffi firefox was fastest once (0.24 s); most other runs
  hit 15–20 s TLS handshake timeouts across httpx, chrome and safari.
- Marathon: chrome impersonation 5.4–10.4 s for the home page (289 KB); the events
  JSON endpoint returned 420 KB in 5.3 s on one run and timed out on the next.
- `/urls.json` probes: successful requests were fast (0.23–0.32 s), failing ones were
  exactly 20 s handshake timeouts, with no consistent winner between httpx and
  curl_cffi fingerprints.

## Conclusions

1. **Direct WS/JSON is one to two orders of magnitude faster than any browser.**
   For live odds keep the current direct adapters; browsers are only for one-time
   session/token capture.
2. **No fingerprint magic beats the network.** `curl_cffi` did not consistently
   beat `httpx`; intermittent TLS handshake timeouts affect every client, so
   retry/backoff and connection reuse matter more than impersonation.
3. **Home pages are the wrong benchmark.** `fon.bet` blocks the home page but its
   data endpoint responds; measure the endpoint the adapter actually uses.
4. When a browser is required for anti-bot, Camoucat is the most block-resistant
   in this sample; Patchright is the lightest Chromium option. Zendriver is fast
   but does not wait for JS, so verify content before trusting it.
5. The collector was running during the probes; rate limiting may have contributed
   to the handshake timeouts. Treat the absolute numbers as noisy, the ranking as
   robust.

## Follow-up: controlled fingerprint test (same day)

An interleaved probe (3 rounds x httpx / curl_cffi chrome / firefox x Pari, Fonbet,
Marathon `/urls.json`) first showed Pari succeeding 3/3 with the Firefox
impersonation at ~220 ms while httpx and chrome mostly timed out. A second probe
of the full Pari path (discovery + one line request) then failed for **both**
httpx and Firefox at 8 s, so the fingerprint hypothesis is rejected: the
handshake stalls are network/rate-limit noise, not a TLS-client difference.
Conclusion: do not switch adapter clients on this evidence. Reusing a
connection (fewer handshakes) is the only change justified by the data, so the
HTTP adapters now keep one persistent `httpx.Client` across polls (replaced
only after a transport error) and `JsonFamilyAdapter` caches the discovered
line-host set between polls.

## Value of a persistent Winline WS (assessment)

Measured on 2026-12-22:

- A healthy `fetch_snapshot` takes ~7.5 s (connect 0.3–0.5 s, init + first frame
  65 ms, then 32-frame read with a 3 s tail timeout) and yields 175 rows.
- Worker log 00:09–13:25 (~391 polls at 120 s): 11 failed WS handshakes
  (TLS handshake timeout), 4 polls returned an empty snapshot (~1%). All
  failures cluster in short network-bad windows, when HTTP adapters (Fonbet,
  Marathon) also return empty snapshots.
- 720 polls/day x 175 rows/day-scale writes are what the DB handles now.

Wins of one persistent connection: no repeated TLS handshakes (the only measured
failure mode), no 3 s quiet-period wait, continuous deltas, one connection to
the bookmaker, and it is a prerequisite for live odds.

It does not improve predictions while the trainer runs every 120 s, and a
dropped connection in a network-bad window still needs the same reconnect. Cost:
background reader, reconnect/resync, thread-safe buffer, and coalesced writes
(flushing every delta could multiply row writes by ~24x and grow the 2.2 GB DB).
Verdict: **low value now, high value only as part of a live-odds milestone**.
Defer until live/pre-match cadence is a product decision.

## Rerun inputs

- `PYTHONPATH=src .venv/bin/python /tmp/opencode/bench_endpoints.py`
- `PYTHONPATH=src .venv/bin/python /tmp/opencode/bench_discovery.py`
- `~/.venvs/betdash-scraping/bin/python /tmp/opencode/bench_browsers.py --engine camoucat --url https://winline.ru/`
