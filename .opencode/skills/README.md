# Downloaded agent skills

Curated from the three catalogues reviewed on 2026-11-27:

- <https://cursor.directory/>
- <https://opencode.im/categories/mcp-integrations>
- <https://www.kimi.ai/ru/resources/opencode-skills>

Only tools that fill a real gap in this project were installed. Skills already
available in this OpenCode environment were not duplicated.

## Installed

| Skill | Source | Why |
|---|---|---|
| `architecture-diagram` | [Cocoon-AI/architecture-diagram-generator](https://github.com/Cocoon-AI/architecture-diagram-generator) | Generates self-contained HTML/SVG architecture diagrams for `docs/` and review packages. MIT. |
| `contextual-commits` | [berserkdisruptors/contextual-commits](https://github.com/berserkdisruptors/contextual-commits) | Preserves intent, decisions, rejected alternatives and constraints in commit bodies, so later sessions do not re-litigate them. MIT. |

## Batch 2: opencodeskills.dev (2026-12-21)

Installed from <https://opencodeskills.dev/#skills> (project scope,
`.opencode/skills/`), matching the actual BetDash stack:

| Skill | Source | Why |
|---|---|---|
| `sqlite-patterns` | [opencodeskills.dev](https://opencodeskills.dev/skills/databases/sqlite-patterns/) | Core DB: WAL/pragmas, busy_timeout, FK, backups (`VACUUM INTO`), migrations, `EXPLAIN QUERY PLAN`. |
| `database-backups` | [opencodeskills.dev](https://opencodeskills.dev/skills/databases/database-backups/) | Backup/restore drills, RPO/RTO, retention for the 2.2 GB SQLite DB. |
| `schema-migrations` | [opencodeskills.dev](https://opencodeskills.dev/skills/databases/schema-migrations/) | Safe schema changes and expand/contract for the append-only DB. |
| `sql-optimization` | [opencodeskills.dev](https://opencodeskills.dev/skills/databases/sql-optimization/) | Query/index tuning on large snapshot tables. |
| `python-type-checking` | [opencodeskills.dev](https://opencodeskills.dev/skills/code-quality/python-type-checking/) | Project gates on `pyright` (0 errors). |
| `ruff-linter` | [opencodeskills.dev](https://opencodeskills.dev/skills/code-quality/ruff-linter/) | Project lints/formats with `ruff`. |
| `pre-commit-hooks` | [opencodeskills.dev](https://opencodeskills.dev/skills/code-quality/pre-commit-hooks/) | Repo has `.pre-commit-config.yaml` and `make pre-commit`. |
| `pytest-patterns` | [opencodeskills.dev](https://opencodeskills.dev/skills/testing/pytest-patterns/) | Large pytest suite (96%+ coverage, 15k lines). |
| `streamlit` | [opencodeskills.dev](https://opencodeskills.dev/skills/data/streamlit/) | Dashboard is a Streamlit app (`dashboard_page.py`). |
| `scikit-learn` | [opencodeskills.dev](https://opencodeskills.dev/skills/ai-ml/scikit-learn/) | Model pipeline uses scikit-learn estimators/pipelines. |
| `mcp-development` | [opencodeskills.dev](https://opencodeskills.dev/skills/ai-ml/mcp-development/) | Repo ships a read-only MCP server (`betdash.app mcp`). |
| `systemd` | [opencodeskills.dev](https://opencodeskills.dev/skills/devops/systemd/) | Worker/dashboard/flashscore run as user systemd services. |
| `python-performance` | [opencodeskills.dev](https://opencodeskills.dev/skills/performance/python-performance/) | Hot worker/trainer path and memory limits. |
| `uv-python` | [opencodeskills.dev](https://opencodeskills.dev/skills/devops/uv-python/) | Repo is managed with `uv` / `uv.lock`. |

## Reviewed and skipped

| Candidate | Reason |
|---|---|
| Understand-Anything | Overlaps with the already-installed `graphify`; 56 MB and token-heavy. |
| Deep-Research skills | Already installed (`research`, `research-deep`, `research-report`, ...). |
| Skill Optimizer | Already installed (`skill-miner`, `skill-personalizer`, `skill-generalizer`). |
| Awesome Agent Skills | Catalogue, not a tool. Its relevant DuckDB, Firecrawl, Playwright and webapp-testing entries are already installed. |
| SuperPM, Cortex, Agent Smith, Agent Skills Framework | Generic product/agent frameworks, not betting or data work. |
| Cursor Data Analyst / Python / Web Scraping rules | Generic IDE rule text; the project already has stronger TDD, data and browser skills. |
| OpenCode.im Exa search | Requires an API key; Firecrawl and `websearch` already cover research. |
| OpenCode.im Playwright / Chromium | Redundant with the built-in `browse` browser and `webapp-testing`. |
| OpenCode.im Context7 | Already configured as an MCP server. |
| OpenCode.im agent-steward | Redundant with the built-in `automation` tool. |
| OpenCode.im Composio | Requires a consumer key and external accounts. |

No betting- or sports-odds-specific MCP/skill was present in these catalogues.
The live-score path remains the SofaScore API plus the existing bookmaker
adapters.

## Batch 3: farmage/opencode-skills (2026-12-24)

Reviewed <https://github.com/farmage/opencode-skills> (67 skills + 10 workflow
commands, MIT, fork of Jeffallan/claude-skills). The full list is in
`SKILLS_GUIDE.md`. Most of the catalogue targets other stacks (TypeScript/JS,
Go, Rust, Java, .NET, mobile, Kubernetes/Terraform/Cloud, SaaS platforms).

| Candidate | Decision | Why |
|---|---|---|
| `pandas-pro` | Installed | `dashboard.py` has 9 lazy `pandas` imports; no pandas-specific skill installed. |
| `cli-developer` | Installed | Public entrypoint is a Typer CLI (`app.cli`); `references/python-cli.md` fits the legacy-flag contract in `specs/cli.md`. |
| `the-fool` | Installed | Unique devil's advocate / pre-mortem / evidence-audit workflow for research and model decisions. |
| `fastapi-expert` | Installed | For `app/api.py` (read-only FastAPI): Pydantic V2 and routing references; skip auth/JWT/async-SQLAlchemy parts. |
| `security-reviewer`, `monitoring-expert`, `devops-engineer` | Skip for now | Useful slices (secret scanning, profiling, GitHub Actions) are narrow; bulk is cloud/pen-test/Prometheus/K8s. |
| `sql-pro`, `spec-miner`, `code-documenter`, `feature-forge`, `architecture-designer` | Skip | Overlap with `sql-optimization`, `sqlite-patterns`, `query`, `documentation-and-adrs`, `writing-plans`, `api-and-interface-design`. |
| `python-pro`, `mcp-developer`, `playwright-expert`, `test-master`, `code-reviewer`, `debugging-wizard`, `api-designer`, `fullstack-guardian`, `secure-code-guardian` | Already covered | Installed locally or provided by the harness (note: local `python-pro` differs from this repo's version). |
| 10 workflow commands (`/discovery/*`, `/planning/*`, `/execution/*`, `/retrospectives/*`, `/common-ground`) | Skip | Jira/Confluence + Atlassian MCP workflow; requires external accounts/services. |

**Installer warning:** `install.sh` uses `cp -r skills/*` / `cp -r .opencode/commands/*`
without conflict checks, so it would overwrite the locally curated
`.opencode/skills/python-pro/` and add 67 skills plus all Jira commands.
Copy only selected skill directories into `.opencode/skills/` instead.
