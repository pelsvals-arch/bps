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

## Project venv check

```bash
uv run pip check   # No broken requirements found.
uv run pip-audit   # No known vulnerabilities found.
```
