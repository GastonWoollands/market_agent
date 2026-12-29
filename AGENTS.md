# Market Agent — coding agents

Personal US research terminal. Delayed data, no trading. UI name: Sector Panel.

v1 is shipped. Decision-layer Phase 1.5 is in the contract: named desk metrics on Ideas (Valuation + Opportunities merged in Phase 1.16). `metric_fy` is the annual fact table. Piotroski F-Score and Altman Z are **not product** — do not show, pack, or rank on them.
Do not implement remaining Northstar gaps (Form 4, filing excerpts, recommendation UI, Alpaca, in-process scheduler, Pi host, `financial_fact` warehouse) unless `docs/northstar.md` §12 is updated to pull that item into the current phase.

The current order is "Strategies plan" in `docs/decision_layer_plan.md` (small caps, strategies, then the Book). Updates are operator-triggered: no scheduler. Work one phase at a time.

Read `docs/northstar.md` before changing product intent, schema meaning, or source stack.
Read `docs/system.md` for orientation (job → table → API → UI).
Read `docs/pipelines.md` before running or adding jobs.
Do not paste those files into chat. Open them when the task needs them.

Read `docs/decision_layer_plan.md` for phase status before starting decision-layer work.

`agent/` is the Outlook/memo **writer** (Anthropic/Gemini SDK, pack-grounded).
This file steers **coding** agents (Cursor, Claude Code). Do not mix the two.
One sanctioned exception: the `generate-outlook-manual` skill lets a coding agent write
the Outlook **only** when the operator invokes it. It reads the stored pack, never fetches,
must pass `citation_issues` + `coverage_issues` + `validate_brief_fields` before
`upsert_outlook_report`, and stamps `model` as `manual/<agent-model>`.
Ad-hoc research the operator asks for in a session follows Northstar §10.2: web allowed, sources dated,
output only in `data/research/`, never written to Postgres or the pack.

Layer conventions: `.cursor/rules/*.mdc`. Workflows: `.cursor/skills/`.
Claude Code: `CLAUDE.md` imports this file. Skills are the same tree via `.claude/skills`.

## Invariants

- Postgres is the system of record. Vendors are never called from the UI or from the writer LLM.
- Jobs are the only writers of market data. API is read-only except operator input (watchlist, Book holdings / cash, theses) and refresh triggers.
- `api/` must not import `ingest`.
- Adapters return frozen Pydantic in `store/canonical.py`. Repos upsert (`ON CONFLICT`). Jobs orchestrate.
- `NUMERIC` / `Decimal` for money, yields, multiples. `float` only inside numpy, then cast back.
- `timestamptz` in UTC; display ET in the UI.
- Host Postgres is port **5433** (`DATABASE_URL` default). Container still uses 5432.
- Yahoo ≤2 req/s, `auto_adjust=False`, HTTP 429 fails fast. Timeouts/5xx retry ≤3.
- Writer: official `anthropic` / `google-genai` SDKs only. No LangChain. No tools. No live fetch.
- Citation check must pass or keep yesterday’s report (`agent/citations.py`).
- Do not add Redis, Kafka, Timescale, pgvector, scraping, or non-US listings beyond the curated list (Northstar §7) without updating Northstar first.
  The one sanctioned unofficial endpoint is Cboe's daily market-statistics JSON (Northstar §6); never parse HTML.
- Street EPS revisions are labeled vendor data. No analyst price targets or recommendation counts are stored; the writer never produces a target.

## Layout

```text
ingest/     vendor adapters
store/      SQLAlchemy models + repos
jobs/       CLI writers
analytics/  Python → Postgres
agent/      pack + Outlook/memos
api/        FastAPI, `def` routes
web/        Next.js (dark terminal)
config/     yaml catalogs
```

Canonical examples: `ingest/yahoo/client.py`, `ingest/fred/client.py`,
`jobs/ingest_yahoo.py`, `store/repos.py`, `api/live.py`,
`web/lib/api.ts`, `agent/outlook.py`.
New JSON vendors subclass `ingest/http.py` `JsonApiClient` (see `ingest/kalshi/`, `ingest/cftc/`,
`ingest/finra/`). Readers and analytics are classes (`api/odds.py`, `analytics/positioning.py`).
Format only the files you touch (`ruff format <files>`): older files would be rewritten.

## Commands

Python 3.12, venv `.venv`, `pip install -e ".[dev]"`.
`make db migrate test api web`
Jobs: `python -m jobs.<module>` or matching `make` targets. See pipelines.md.
Lint: `ruff` (line-length 100). Tests: `pytest`.

## When changing X

- New universe or page, or a stored number changes meaning → Northstar first
- New table for an already contracted feature → Alembic + `store/models.py` + plan; list it in Northstar §8 in the same PR
- New vendor → Northstar §6 first, then new `ingest/<vendor>/`, yaml catalog if needed, job, tests with fixtures
- Outlook prose → `agent/prompts.py` + citation tests; never give the model fetch tools
- UI data → FastAPI schema first, then `web/lib/api.ts`; no vendor calls from the browser
