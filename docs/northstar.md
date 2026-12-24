# Market Agent — Northstar

Personal US research terminal: delayed data, no trading. Fetch → store in Postgres → compute → serve a dashboard → write a daily brief and opportunity list from **stored evidence only**.

**v1 is shipped.** This file is the product contract, not a build plan. Changes must not contradict it. If product intent, sources, universes, pages, or schema *meaning* change, update this document first.

**Product name (UI):** Sector Panel
**Language:** English
**Charts:** TradingView embed
**Host:** Mac now; Raspberry Pi (or similar) later via the same Docker Compose stack — not a current task.

| Need | File |
|------|------|
| Job → table → API → UI | [system.md](system.md) |
| When and how to run jobs | [pipelines.md](pipelines.md) |
| Decision-layer tracker | [decision_layer_plan.md](decision_layer_plan.md) |
| Coding-agent map | [AGENTS.md](../AGENTS.md) |

Column lists, job flags, and formulas live in code (`store/models.py`, `jobs/`, `analytics/`). Do not copy them here.

---

## 1. Goal

Give a single operator a dense, honest view of US markets, then a **decision layer** on stored evidence:

- What macro and sectors are doing (**Live**, **Dynamics**)
- What is cheap vs history and worth reading today (**Ideas**): EV/EBITDA vs own 5y, FCF yield, net debt / EBITDA, ranked within sector; trap flagged; data artifacts shown with the rule that keeps them out of the rank
- Names you track (**Watchlist**)
- A weekday morning **Outlook**: a pack-grounded structured brief (TL;DR → what happened → positioning → drivers → watch today → deep dives on macro / market / policy → invalidation → calendar; see §10.1) covering the US macro spine, what the tape and market-implied odds are pricing, and what is on the calendar in the next sessions
- Fiscal-year **facts** on the valuation universe (`metric_fy`: revenue, earnings, CFO, assets, debt, equity) for growth, accrual, and gems screens. Not computed by the writer
- A **pre-trade read** on every Ticker page (contracted 2026-11-08): seven named rows (valuation, cash, balance sheet / credit, trend, expectations, positioning, event) plus rule-based **risk flags**, so the operator sees what can go wrong before reading the detail. Warnings are colored; nothing is colored "good"; there is no composite verdict
- A sized **Book** with pre-trade risk (contracted 2026-11-08): holdings + cash, per-position and portfolio risk, stress, an "add X for $N" what-if and a sizing limit, plus a **thesis** per name whose invalidation triggers are checked by a job against stored metrics
- Later (not this phase): a **Gems** universe, three-zone recommendation cards, and a constrained rebalance **plan**. Delayed data; **no orders**. Snapshot numbers are packed Python, not LLM. Postgres holds derived screens; Redis is not in the stack.

EA / UK / JP / globe appear as **FRED context series** (policy rate, FX, lag-stamped foreign 10Ys), not as non-US listings or a second terminal.

Every number on screen comes from Postgres. Vendors are never called from the UI or from the LLM.

---

## 2. Non-goals

- Trading, orders, paper fills
- Real-time / WebSocket quotes
- X / Twitter
- Non-US listings as first-class (no `.L`, `.T`, CEDEARs). US-listed ADRs of foreign private issuers (20-F / 6-K filers on NYSE / Nasdaq) are US listings and are in scope from Phase 1.15, through a curated list only (§7)
- Scraping Finviz, Investing.com, TradingView unofficial APIs, Google Finance RPC
- Letting the writer search the web or call Yahoo/SEC at generation time
- Microcap “venture” names without usable XBRL. A **Gems** universe ($300M–$2B market cap, revenue floor in `config/universes.yaml`) is contracted; membership is not built yet
- Redis, Kafka, TimescaleDB, pgvector — not until a measured need. Derived Postgres tables (`quant_score`, later `portfolio_snapshot` / `portfolio_plan`) are the cache
- GraphQL; FMP / Polygon as extra market vendors (Yahoo + SEC cover prices and fundamentals)
- A full XBRL `financial_fact` warehouse or raw EDGAR HTML in hot tables
- LLM-owned weights, entries, targets, or stops. Python fills numeric snapshots; the writer narrates the pack. The Book **sizing limit** is risk arithmetic (largest position whose 1-month 95% loss fits the operator's loss budget), not a recommended weight. The **reverse DCF** outputs the growth the price implies, never a fair value, upside or price
- A composite buy / sell verdict, letter grade or "good" (green) coloring on the pre-trade read. Rows show named numbers; only warnings carry color. The Ideas rank appears there only if the score validation (decision_layer_plan R1) supports it
- Vendor price targets and recommendation counts. Third-party **street EPS revisions** are allowed as labeled vendor data (2026-10-31; price targets and recommendation counts dropped 2026-11-03); the writer may cite them from the pack but never produces a target
- Single-name CDS quotes and per-bond TRACE prices / yields: licensed data (S&P/Markit, LSEG, FINRA TRACE data program), not on any free API. The substitute is the equity-implied credit bucket (§9) placed on the FRED ICE BofA rating curve
- Piotroski F-Score or Altman Z as a screen, badge, rank input, or pack field. `metric_fy` stays; F/Z are not product
- LLM “moat” scores or fit-percentage gauges
- P/E or P/B as a rank input. TTM net income and equity are stored from Phase 1.15 (2026-11-07); P/E, P/B and ROE are shown for **banks** only, where EV/EBITDA does not apply. The universe ranks on EV/EBITDA + FCF yield. Interest coverage is **in scope** once `InterestExpense` is stored (2026-10-31, see decision_layer_plan Phase 1.6)
- In-process job scheduler (APScheduler). Unattended runs are `cron` / `launchd` calling CLIs when you want them; until then, operators run `make` / `python -m jobs…`

Do not implement a non-goal because it appeared in an older plan. Change this section first.

---

## 3. Pages

| Tab | Job |
|-----|-----|
| **Live** | The read (stored Outlook `headline` / `live_md` / `expect`), regime & conditions band (growth/inflation/policy/volatility from `regime_snapshot`, Risk-On score, net liquidity), regime header (index, breadth, vol, duration, dollar, credit), global markets (`intl_section`), same-day Treasury yields (`yields_section`, bp moves), breakpoints (anomalies), outlier/co-move chips, Risk-On factors, today and the last two sessions’ catalysts, watchlist outliers, sector tape, Polymarket odds, existing FRED drill-down chart |
| **Outlook** | Structured brief (§10.1 sections; legacy macro / market / near-term as fallback), numeric snapshot from the pack, news tape, near calendar, **sources freshness table** |
| **Dynamics** | RRG, indexed relative performance, sector table, correlation, lead-lag |
| **Ideas** | One grid for the valuation universe (Valuation + Opportunities merged, Phase 1.16). Shortlist (top 25) / All / Excluded. Named desk metrics (EV/EBITDA, own-5y %ile, FCF yield, ND/EBITDA, EBITDA 1y, 12-1) + sector-neutral rank + trap; names failing a data rule show the rule, never a rank; names without a comparable multiple show "no score". Memos on top names (gems **inside** the $1B+ universe until universe D ships). Insider column omitted until Form 4. `/valuation` and `/opportunities` redirect here |
| **Watchlist** | User tickers, quote cards, TradingView widget |
| **Ticker** (`/t/[ticker]`) | One name in depth. Above the fold: the **pre-trade read** (seven rows, each a named number with as-of and source: valuation, cash generation, balance sheet / credit, trend, expectations, positioning, event) and **risk flags** (rules with yaml thresholds), then the thesis and Book position when they exist. Below, four collapsible sections: business numbers (FY + quarterly TTM, dilution), valuation & peers (own history, implied growth, peer table), credit (implied bucket, curve, maturities), market (technicals, relative strength, risk, options, short interest, revisions). News and events last |
| **Compare** | 2–6 tickers side by side: desk metrics, solvency, risk, 1y rebased performance, pairwise correlation, rank. Side by side only — swapping a holding is Book Phase 3.5 |
| **Book** | Sized holdings + cash entered by the operator; weights, P&L, sector stack; portfolio vol, 1-month VaR / expected shortfall, risk contribution per position, top correlated pairs; historical and factor stress; "add X for $N" what-if with a sizing limit; theses with trigger state. Rebalance plan later (Phase 3b). **Contracted 2026-11-08, not shipped** |
| **Gems** | Small/mid screen ($300M–$2B cap) — **not shipped** |

**Honest constraint:** $1B+ TTM revenue is mid/large cap. “Early gems” here means *mispriced or improving quality names with full SEC history*, not seed-stage. The on-screen language is **multiple, yield, growth, leverage, cash conversion** — not F-score, Z-score, or sleeve unit-ranks as the primary read. Recommendation cards (later) are three zones: header, desk snapshot, book impact if holdings exist. Explain is the ratios and their as-of dates. Not shipped.

---

## 4. Architecture

```text
ingest adapters  →  jobs (CLI)  →  PostgreSQL  →  FastAPI  →  Next.js
                         │
                         ├→ analytics tables (same DB)
                         └→ evidence_pack JSONB → agent (Outlook + top-N memos)
```

| Layer | Choice | Why |
|-------|--------|-----|
| DB | **PostgreSQL 16** in Docker Compose + named volume | Concurrent API + jobs, JSONB, proper types, Pi-portable |
| Migrations | Alembic | Schema is the contract |
| ORM | SQLAlchemy 2.0 **sync** + Pydantic schemas | Jobs and API share models |
| API | FastAPI, `def` routes (threadpool) | One connection style |
| Jobs | Python CLIs (`python -m jobs…` / `make`) | Timezone `America/New_York` in pipelines.md |
| HTTP | `httpx` + token bucket; Yahoo via `yfinance` | FRED/SEC use httpx; Yahoo ≤2 req/s (`curl_cffi` TLS) |
| UI | Next.js + Tailwind + shadcn | Dense dark terminal |
| Charts | TradingView embed; Recharts/SVG for sparklines, RRG, heatmap | Don’t rebuild a charting platform |
| LLM | Official Anthropic or Gemini SDK; template fallback | Writer only, pack-grounded |

**Postgres is the system of record.** No SQLite. Optional Parquet export can come later for notebooks; do not dual-write. `yfinance` may keep a small local timezone cache; that is not market data.

Adapters return frozen Pydantic in `store/canonical.py`. Repos upsert (`ON CONFLICT`). Jobs orchestrate. `api/` never imports `ingest`.

---

## 5. Postgres

One service, one volume, one database. See `docker-compose.yml`. Setup and backup: pipelines.md.

- App reads `DATABASE_URL` (default `postgresql://market:market@localhost:5433/market_agent`; container still listens on 5432)
- Jobs are the only writers of market data. API is read-only except operator input (watchlist, Book holdings / cash, theses) and refresh triggers
- `ON CONFLICT` upserts everywhere (idempotent jobs)
- `timestamptz` always; store UTC, display ET in the UI
- Money, yields, multiples: `NUMERIC` — never `float` for values you compare or rank
- JSONB for evidence packs, news extras, Polymarket raw
- SQLAlchemy pool_size 5, max_overflow 5 — enough for one user

Vanilla Postgres is enough for ~900 names × 10y daily bars. Do not add 1-minute bars for the full universe.

---

## 6. Source stack

Frozen for v1. A new vendor is a contract change: update this section first. Catalogs in `config/`. Cadence (intended, not scheduled) is in pipelines.md.

| Input | Vendor | Typical cadence |
|-------|--------|-----------------|
| Daily OHLCV plus split events (same request), sector ETFs, proxy levers (gold = GLD), same-day Treasury yield indices (^IRX/^FVX/^TNX/^TYX) and ICE dollar index (DXY = `DX-Y.NYB`) | Yahoo via `yfinance` behind `YahooClient` | 16:30 ET |
| Quote tape (delayed) | Same yfinance session | 60s in session when you re-run |
| Pre/post 5m gaps | Yahoo 5m | ~07:30 ET, **tape + watchlist only** |
| Yields, VIX, CPI/PCE (as indexes; pack computes YoY/MoM), OAS, DXY (spine), WTI/Brent/copper, real yield, breakevens, payrolls, claims, durable goods, debt/GDP, ECB/BOJ/PBOC policy, dollar crosses (EUR/JPY/GBP/MXN/BRL/CNY), lag-stamped foreign 10Ys, FOMC SEP (fed funds median / range / central tendency by year, longer-run median, GDP / unemployment / PCE / core PCE medians; `pack_view: sep`, kept out of Live and macro rows) | FRED (`config/fred_series.yaml`) | 06:00 ET |
| Fed / inflation / recession / geo odds | Polymarket Gamma API (`config/polymarket_slugs.yaml` slots + match rules; ingest resolves the current slug) | 15–60 min in session |
| Headlines | Google News RSS (`config/news_queries.yaml`; short newsroom-style queries, every request carries `when:{freshness_days}d`), title + link only | 30 min |
| Market wire + watchlist company news, with vendor summaries | Finnhub free REST (`/news?category=general`, `/company-news` per watchlist symbol, ≤5 per name, 2-day window); summary stored only when it is not a copy of the headline; no article fetching | 30–60 min in session, ~07:30 ET |
| FOMC statements, minutes, Chair speeches, testimony | Fed Board RSS (`press_monetary`, `speeches`, `testimony`) via `ingest/fed_rss`, plus the official `www.federalreserve.gov` article each recent item links to when the RSS text is only a title or venue line (capped body text, ≤2500 chars, 14-day lookback; no crawling, no other hosts) | 30–60 min in session |
| Earnings calendar + EPS/rev est. | Finnhub free. Scope: every stored instrument (contracted 2026-11-08), read from the unfiltered calendar one **day** per request and filtered to stored tickers; a day that returns the row cap falls back to per-symbol requests for the stored names | 07:00 ET |
| FOMC, CPI, PCE, NFP, GDP, JOLTS, Chair/Jackson Hole speeches, FOMC minutes, Beige Book, ISM, Treasury refunding, ECB/BoE/BoJ, elections | curated `config/catalysts.yaml` | hand, yearly |
| TTM metrics + valuation membership | SEC EDGAR companyfacts (bulk zip, then incremental). US GAAP 10-K / 10-Q, and IFRS 20-F / 6-K for the curated foreign filers (§7). Includes share-based compensation (cash-flow add-back, YTD-differenced like CFO) and the 10-K debt maturity schedule (principal due in the next 12 months and in year two) | nightly / monthly |
| Quarterly statements for curated foreign filers whose SEC XBRL has no recent quarters (20-F-only filers; 6-K quarters are often untagged) | Yahoo quarterly income / balance / cash-flow statements via `YahooClient`, same 2 req/s budget. Labeled vendor data (`metric_ttm.source = yahoo`). SEC wins on the same period; Yahoo only writes TTM points newer than the latest SEC point. Statements must be in USD (`financialCurrency`), or the name is skipped | nightly, with `ingest_sec` |
| Fiscal-year snapshots (growth, accrual, gems inputs) | Same companyfacts (zip or per-CIK JSON); curated columns only | with `ingest_sec` |
| Charts | TradingView widget | client-side, no ingest |
| Credit curve: ICE BofA OAS + effective yield by rating (AAA…CCC), DGS1, Moody's Baa–Aaa, NFCI, STLFSI4 | FRED (catalog expansion, not a new vendor) | 06:00 ET |
| Vol indices ^VIX9D, ^VIX3M, ^VVIX, ^SKEW | Yahoo, tape catalog in `config/universes.yaml` | 16:30 ET |
| Option chains (per expiry: strikes, bid/ask, last, volume, OI, Yahoo IV) | Yahoo `option_chain` via `YahooClient`, same 2 req/s budget. **Scope:** watchlist + Ideas shortlist (score top 25) + SPY / QQQ / IWM / sector ETFs, nearest 4 monthly expiries (+ the first expiry after earnings when within 45 days), strikes within ±30% of spot stored; never the full valuation universe | ~15:45 ET (after-hours quotes widen) |
| Street EPS revisions: consensus EPS now vs 7 / 30 / 60 / 90 days ago, analysts revising up / down (7d / 30d). No price targets or recommendation counts (decided 2026-11-03: they lag the price and read as a target) | Yahoo `quoteSummary` `earningsTrend` for the watchlist ∪ Ideas shortlist (score top 25) | daily |
| Short interest (shares short, days to cover, change), twice monthly | FINRA API Platform `otcMarket/consolidatedShortInterest`, public, no key (covers exchange-listed names) | settlement + ~8 days |
| Positioning: Traders in Financial Futures (S&P 500, Nasdaq-100, Russell, Treasuries, VIX futures) | CFTC Public Reporting (Socrata) API, no key (`config/cftc_contracts.yaml`) | weekly (Fri for Tue) |
| Index range markets (S&P 500 / Nasdaq-100 close ranges → implied distribution), Fed decision / recession (no CPI: Kalshi lists core CPI month-over-month, Polymarket year-over-year) | Kalshi public trade API v2 read endpoints, no key (`config/kalshi_series.yaml`) | 15–60 min in session |
| Market put/call ratios (total, equity, index, SPX, VIX) and volume / OI by product | Cboe daily market-statistics JSON (`cdn.cboe.com/data/us/options/market_statistics/daily/<date>_daily_options`), the data feed behind the public page; history backfills by date | 18:00 ET |

**Contracted, not ingested yet:** SEC `submissions` JSON, official Form 4 XML, official 10-K/10-Q HTML for Item 1A and Item 7 excerpts only. Same `SEC_USER_AGENT` and rate limit. Not a third-party scrape. Not a `financial_fact` warehouse.

**Polymarket:** store implied probability + liquidity **per catalog slot** (front FOMC, core CPI YoY, recession, …). Gamma slug rotates in place on `odds_snapshot`. UI label: market-implied; thin books are noisy. Do not scrape polymarket.com.

**Yahoo:** ≤2 req/s, `auto_adjust=False`, HTTP 429 fails fast. Timeouts/5xx retry ≤3.

**Cboe:** the one sanctioned unofficial endpoint (2026-10-31). It is a JSON file, not HTML parsing; the adapter validates the shape and fails loud when Cboe changes it. Do not parse cboe.com HTML pages. From the 2026-11-09 file, `SPX + SPXW` is named `SPX + SPXW + SPXO`; both spellings feed the one `spx` series.

**Kalshi / CFTC / FINRA:** read-only public endpoints, no account. Kalshi thin books are noisy, same UI label as Polymarket (market-implied). FINRA fixed-income datasets are market-wide aggregates behind a free credential; not ingested.

Do not add scraping, unofficial APIs, or non-US listings beyond the Cboe exception above. Expanding the FRED catalog is not a new vendor. International **listings** stay out, but international **indices** (Nikkei, DAX, FTSE, HSI, CSI 300) and **EM ETFs** (EEM) via Yahoo are permitted for context.

---

## 7. Universes

| Tier | Contents | Stored history |
|------|----------|----------------|
| **A Tape** | US indices/ETFs + Treasury yield indices + international indices (Nikkei, DAX, FTSE, HSI, CSI 300) + EEM in `config/universes.yaml` | daily + quotes + 5m extended |
| **B Valuation / Opportunity** | US NYSE/Nasdaq, TTM revenue ≥ $1B, usable XBRL, Yahoo history; plus the curated foreign filers in `valuation.foreign_filers` | daily bars + SEC TTM (Yahoo TTM for foreign filers when fresher) + fiscal-year facts + valuation + ratio snapshot / gem flag |
| **C Watchlist** | user-defined | daily + 5m + TV chart |
| **D Gems** | US listings, market cap $300M–$2B, TTM revenue floor in yaml, usable XBRL | **not built**; flags may appear on B via `quant_score.is_gem_candidate` |

Build B from SEC tickers + `companyfacts` (prefer bulk zip once, then incremental). Rebuild membership monthly. A member whose last daily bar is older than the market's last five sessions (delisted, acquired) leaves B: `prune_valuation` removes it and its stored multiples, and only after a full, failure-free valuation price run. A monthly rebuild may re-list a dead name; the nightly prune drops it again. Its history stays in the database. **Foreign filers** enter B only through `config/universes.yaml` `valuation.foreign_filers` (ticker, ADR ratio, bank flag), never by the automatic screen: an ADR ratio other than 1 changes market cap and EV, and 20-F data is annual. They must report in USD; ARS reporters (YPF, PAM) stay out until a currency path is contracted. Floor: `config/universes.yaml` `valuation.min_revenue_usd`. Gems thresholds live in the same file under `gems`; do not Yahoo-ingest D until a later phase screens SEC-first.

---

## 8. Schema

Table **purpose** lives here. Columns and constraints live in `store/models.py` and `alembic/versions/`. Adding a column that does not change product intent does not require a Northstar edit. Adding a table, vendor, universe, or page does.

Keep vendor payloads out of hot tables. Polymarket `raw` JSONB is the exception.

| Group | Tables | Purpose |
|-------|--------|---------|
| Identity | `instrument`, `universe`, `universe_member` | Tickers; `tape` / `valuation` / `watchlist` (later `gems`). `sector` = approximate GICS from the SEC SIC code (`config/sic_sectors.yaml`), `industry` = SEC `sicDescription` |
| Market | `bar_daily`, `quote_latest`, `bar_intraday`, `stock_split` | Daily history, delayed last, 5m for tape ∪ watchlist only; Yahoo split events (closes are split-adjusted, SEC share counts are not) |
| Macro | `macro_series`, `macro_observation`, `odds_snapshot`, `regime_snapshot` | FRED prints; Polymarket implied yes keyed by catalog slot; daily growth / inflation / policy / volatility classification from stored FRED |
| Fundamentals | `metric_ttm`, `metric_fy` | Point-in-time TTM and fiscal-year facts from SEC companyfacts (no `financial_fact` warehouse). `metric_ttm.source` is `sec` or `yahoo` (curated foreign filers only, labeled vendor data). TTM net income and equity feed P/E, P/B, ROE for banks. FY is for growth, accrual, gems — not an on-screen F/Z |
| Derived | `valuation_daily`, `rrg_point`, `return_stats`, `risk_stats`, `opportunity_score`, `score_exclusion`, `quant_score` | Python → Postgres; the writer never computes these. `score_exclusion` lists valuation members kept out of the ranking by a data-quality rule, with the numbers behind it. `risk_stats` is per-name vol / downside vol / beta / drawdown from adjusted closes. `quant_score` holds a gem flag and ratio snapshot; legacy `f_score` / `z_score` columns stay NULL |
| News / calendar | `news_item`, `event_item`, `policy_item` | RSS headlines plus Finnhub `wire` / `company` rows (`summary` nullable, `query` = ticker for company); YAML catalysts (FOMC/CPI/PCE/NFP/GDP/JOLTS/speeches/minutes/Beige Book/ISM/Treasury/central banks) + Finnhub earnings; official Fed Board RSS (speech/statement/minutes/testimony excerpts) |
| Agent | `evidence_pack`, `outlook_report`, `opportunity_memo`, `job_run` | Pack JSONB, briefs, memos, run log |
| Book (contracted 2026-11-08) | `portfolio`, `portfolio_holding`, `portfolio_snapshot`; `book` universe | Operator-entered cash and holdings (shares, average cost, opened date). The `book` universe mirrors holdings so every scoped job (bars, risk, options, estimates, earnings) covers them. `portfolio_snapshot` is the job-computed risk read (JSONB) with its as-of |
| Thesis (contracted 2026-11-08) | `thesis`, `thesis_trigger`, `thesis_evidence` | Operator-written thesis per name (≤ 3 lines, horizon, pre-mortem, up to 3 pillars), an append-only log of dated evidence for or against a pillar, a frozen snapshot of the desk metrics at entry and at close, and invalidation triggers chosen from a fixed menu bound to stored metrics; a job writes each trigger's state and when it fired |
| Market signals (contracted 2026-10-31, built per phase) | `credit_implied`, `credit_anchor`, `option_chain_snapshot`, `option_stats`, `eps_revision`, `short_interest`, `cot_position`, `options_market_stats`; Kalshi rows on `odds_snapshot` (source + slot) | Implied credit bucket with its inputs; per-expiry chain rows for the scoped names and the derived daily IV / skew / put-call row; street EPS revisions; FINRA short interest; CFTC TFF positioning; Cboe market put/call |

---

## 9. Analytics

All of this is Python → Postgres. The writer never computes a multiple. Weights and windows live in the named modules.

**Risk-On (−1…+1):** z-score blend of inverse VIX, HYG/LQD, RSP/SPY, 2s10s (not inverted), cyclicals vs defensives. `analytics/risk_on.py`. Polymarket odds are **displayed**, not mixed into the score.

**RRG:** JdK RS-Ratio / RS-Momentum vs SPY. `analytics/rrg.py`. Quadrants Leading / Weakening / Lagging / Improving.

**Valuation:** point-in-time TTM EBITDA; EV = market cap + net debt, with SEC share counts put on the split basis of the closes (`analytics/splits.py`). The SEC count (`ingest/sec/shares.py`) is the cover-page or balance-sheet count up to 200 days old, else the period's weighted average, else either up to 400 days old; a count 1000× off its reference (average, or net income ÷ basic EPS) is a unit slip and is rescaled, and a name with no usable count (per-class-only tags, e.g. V, COKE) has no shares rather than a stale one; percentile vs that name’s own 5y distribution; 1y decomposition ≈ EBITDA growth × multiple change. `analytics/valuation.py`.

**Opportunities — quant first, LLM second**

```text
valuation universe → data-quality filters → sleeve scores → rank → writer on top 15–25
```

Sleeves in `analytics/scores.py` are a **sort key**, not the grid: Cheap 0.30 (1 − own 5y EV/EBITDA percentile), Quality 0.25 (FCF margin and FCF yield), Change 0.20 (1y EBITDA growth), Setup 0.15 (63-session return), minus Risk (trap + net-debt/EBITDA vs 8x). Value trap = cheap + falling EBITDA. **Insider is omitted from the UI** until Form 4; do not display the stub 0.5. Accrual (CFO > net income from `metric_fy`) is a yes/no/unavailable **badge**, not a sleeve.

**Desk metrics (the product language).** Every recommendation row is multiples, yields, growth, leverage, cash conversion:

- EV/EBITDA and own 5y percentile (`valuation_daily`)
- FCF yield (TTM FCF / EV) and FCF margin
- EBITDA YoY; revenue YoY from FY when present
- Net debt / EBITDA
- Trap badge

Do not show sleeve unit-ranks (0–1) as the primary columns once those fields are on the API. Interest coverage ships with stored `InterestExpense`.

**Bank read (Phase 1.15).** Banks are flagged in `valuation.foreign_filers` (and later by SIC). EV/EBITDA, the 5y percentile, the Opportunities rank and the Merton bucket do not apply to them. Instead they show P/E (market cap ÷ TTM net income), P/B (market cap ÷ latest equity) and ROE (TTM net income ÷ average equity), each with its as-of date and source. `analytics/bank.py`. Not a sleeve and not a rank input.

**Not product:** Piotroski F-Score and Altman Z. Do not show them, pack them, or feed F into quality. Do not hard-cut F ≥ 7. Nothing computes them: the Piotroski / Altman modules were removed (2026-10-29) and the legacy `quant_score` columns are written NULL. Gem candidate flag uses yaml thresholds (cap band, revenue growth, FCF yield, D/E); fail negative book equity. Insider ownership is not required until Form 4.

**Equity-implied credit bucket (Phase 1.11).** Merton / KMV distance to default (DD) from stored inputs: market cap (close × TTM shares), 1y equity vol from adjusted closes, default point F = (current liabilities − current deferred revenue) + ½ (total liabilities − current liabilities) from the latest 10-Q/10-K instant, r = DGS1, T = 1y. DD is placed on the median DD of each rating bucket in a reviewed calibration set (`config/credit_calibration.yaml`: ticker, bucket, as-of, source), and the output is the **implied bucket** plus that bucket's ICE BofA OAS from FRED. The bp figure is the bucket's market quote, not a per-name spread, and a DD below the CCC anchor reads "below CCC". The page always shows E, F, σ and DD beside the bucket. Raw N(−DD) is not shown: it prices investment grade at ~0bp (the credit-spread puzzle). Excluded: the Financials and Real Estate sectors plus `exclude_tickers` (captive finance, custody) in the yaml; this also drops payment networks, and narrowing the cut to banks / insurers / REITs by industry is a follow-up. This is not an F/Z return: every input is visible, and the output is a bucket on a market curve, not an unlabeled score. It is never a rank input or a sleeve.

**Options read (Phase 1.12).** From stored chains: 30d ATM IV (interpolated across expiries), IV ÷ 1y realized vol, put/call by volume and by OI, 25-delta skew proxy (IV at 90% vs 110% moneyness), term structure (front vs ~3m IV), expected move to the next earnings date (front straddle mid ÷ spot). IV is recomputed from bid/ask mid with Black-Scholes on the out-of-the-money side only; zero-bid and wide quotes (spread > ½ mid, 10c floor) fall back to a same-session trade or are dropped, as are prices that rise moving away from spot and strike-neighbour IV outliers. Interpolation across expiries is linear in total variance. The expected move is read only when earnings are within 45 days. IV rank / percentile shows only after 252 stored sessions. Market panel: VIX ÷ VIX3M (above 1 = inverted), VIX / VVIX / SKEW with 1y percentile, Cboe put/call by product with 1y percentile and the equity 10-day mean.

**Pre-trade read and risk flags (contracted 2026-11-08).** Read-time from stored rows; no new table. Each row is named numbers with as-of and source; the comparison is the name's sector median (and own 5y history where stored). Banks show P/E, P/B, ROE in the valuation row. Risk flags are rules with thresholds in `config/risk_flags.yaml` (e.g. net debt / EBITDA, interest cover, debt due in 12 months vs cash + FCF, dilution 1y, accrual "no", implied bucket at or below B, earnings within 10 sessions, stale TTM, an active `score_exclusion` rule, a tripped thesis trigger). A flag states the rule and the number. Flags are not summed, weighted or ranked. `analytics/risk_flags.py`.

**SBC-adjusted cash (contracted 2026-11-08).** FCF − SBC and its yield on EV are shown next to FCF and FCF yield. The Ideas Quality sleeve keeps FCF until the operator decides from a measured top-25 impact. Net dilution (share count 1y) stays the buyback-aware read; the pair is not double counted.

**Debt maturities (contracted 2026-11-08).** Principal due within 12 months and in year two from the latest 10-K, against cash + TTM FCF. Annual only; the row carries the 10-K date.

**Reverse DCF / implied growth (contracted 2026-11-08).** Solve for the constant annual growth g over 10 years of **unlevered** cash flow, U = TTM FCF − SBC + interest expense × (1 − 21%), such that the present value plus a terminal value (2.5% growth) equals today's EV. Stored FCF is CFO − capex, which is after interest, so it cannot be set against EV without the add-back. Flows and the terminal value use the same end-of-year timing; the terminal value's share of EV is shown. Shown for discount rates 8% / 9% / 10% (no CAPM point WACC), next to revenue CAGR 5y, FCF CAGR and EPS revisions. Unavailable when U ≤ 0, when net debt is positive and interest expense is not stored, for banks and for names without a comparable EV; when the TTM FCF margin is more than 5 points above its 5y average the row says so (cyclical peak). Output is a growth rate only. `analytics/expectations.py`.

**Book risk (contracted 2026-11-08).** From 1y of adjusted daily log returns: covariance shrunk with Ledoit-Wolf toward constant correlation; current vol per name as EWMA (λ = 0.94) beside 1y vol. Portfolio vol, 1-month 95% VaR (parametric and historical on overlapping 21-day returns of today's weights) and 97.5% expected shortfall; Euler risk contribution per position (wᵢ(Σw)ᵢ / σₚ); sector weights; top correlated pairs. Stress: historical replay of today's weights over windows in `config/stress_scenarios.yaml`, and factor shocks (SPY, rates via TLT, dollar via UUP) from 1y regression betas with shock sizes in the same file. A name with less than a year of history uses its sector ETF as proxy and says so. Sizing limit = largest position whose 1-month 95% loss fits the operator's loss budget (% of NAV, yaml). The what-if recomputes the same read with a hypothetical cash-funded add. No Sharpe on the primary view (a trailing 1y Sharpe on one book is noise). `analytics/portfolio_risk.py`.

**Thesis triggers (contracted 2026-11-08).** Fixed menu: price below a level, close below 200d SMA, drawdown from entry, net debt / EBITDA above, EBITDA 1y below zero, consensus EPS down over 30d by more than a level, implied credit bucket at or below a bucket, horizon date reached. A nightly job evaluates them after risk / credit / estimates and records state and `fired_at`. Free-text-only theses are allowed but carry no trigger state. A **pillar** is one claim bound to a stored metric and a direction (e.g. EBITDA margin, up); the read shows its entry value beside today's, with as-of dates, and no score. Evidence against the thesis is listed first. No target, stop or conviction grade.

**Correlation / lead-lag:** 63-session corr on sector ETFs; lags −5…+5. `analytics/corr.py`. Default finding is usually same-day — still show it so the brief cannot invent leadership.

**Macro pack:** Python turns stored FRED history into writer-facing rows (bp changes, CPI/PCE YoY/MoM, payrolls change, named facts such as 2s10s and funds-vs-2Y). `analytics/macro_pack.py`. The writer never computes these.

**Outliers / co-moves:** trailing z of 1-day changes across a small stored universe (2Y/10Y/30Y yields, VIX, dollar, yen, credit, SMH, IWM, XLK/XLU). Ranked chips plus jointly extreme sets with numbers and an optional writer-only `hint` (including `front_long` for 2s vs 30s). No causal verbs. `analytics/drivers.py`. The writer never computes these z-scores. Pack facts include `dgs2_d1_bp` and `dgs30_d1_bp`.

**Regime classification:** Structured macro environment detection stored in `regime_snapshot` table. Classifies growth (expansion/slowdown/recession/recovery), inflation (accelerating/stable/decelerating), policy (tightening/neutral/easing), and volatility (suppressed/normal/elevated) with confidence scores. `analytics/regime_detect.py`. Job: `jobs/compute_regime.py`. Run after `ingest_fred` and before `build_pack`. Surfaced on Live (latest snapshot) and packed for Outlook.

**Liquidity conditions:** Net liquidity = Fed Balance Sheet (WALCL) - (Reverse Repo + TGA). Rising net liquidity historically correlates with risk asset strength. WoW change flags material shifts. `analytics/macro_pack.compute_net_liquidity`. Packed in `evidence_pack.liquidity` and computed read-time for `GET /live`.

**Anomaly detection:** Identifies unusual cross-asset behavior — correlation breakdowns (SPY/10Y moving same direction vs historical negative correlation), z-score extremes (>2σ moves), breadth divergences (SPY up while RSP/IWM down). `analytics/anomaly_detect.py`. Packed in `evidence_pack.anomalies` with severity scores (top 3 by severity for writer context) and surfaced read-time on Live as "Breakpoints".

---

## 10. AI layer

Unattended local = `cron` / `launchd` → Python job → Anthropic or Gemini (official SDKs). Template fallback when the API is down. No in-process scheduler. Ollama can wait.

**Evidence pack** (Python, stored JSONB) includes index/sector returns, a precomputed macro snapshot (levels, bp/YoY deltas, `lag_days`, named facts), a `judgment` object (takeaways, tensions, watch, invalidation, outliers, co_moves, `policy_comms`), Risk-On, RRG, labeled Polymarket odds, stored headlines selected by one read-time rule set (`config/news_sources.yaml`, `analytics/news_rank.py`, shared with `GET /outlook`): drop blocked publishers and junk title patterns, drop duplicate stories, rank by publisher tier then recency, then cap per bucket (3 over 48h, 6 for the Finnhub wire; bucket = category, or category + ticker for company news); rows keep the vendor `summary` when present. Nothing is filtered at ingest, so rule changes apply to stored rows. last-72h official Fed `policy_items[]`, `sep` (latest SEP from FRED: medians by projection year, funds-rate range and central tendency, `median_vs_dff_bp`, `implied_25bp_moves_current_year`, `median_next_year`; only the current release is stored and a pack dated before it gets none; dots are anonymous, so no per-participant view) and `fomc_vote` (newest rate-decision statement through `as_of`: tally, unanimity, each dissenter with their own preferred action and direction, voters when listed, `complete` false when a capped body lost the dissent names; `analytics/fomc.py`), near vs later events, watchlist outliers, top opportunity rows, `regime`, `liquidity`, `anomalies`, same-day `yields_live` (Yahoo levels + bp), `extended_hours` (pre/post-market gaps from stored 5m bars vs the last daily close, outside the cash session only), `session.phase` (pre_open / intraday / after_close / closed, ET clock at build time), and a `sources[]` freshness table. `agent/pack.py`; the writer receives the compact `writer_pack` slice of it (headlines spread one per bucket first, up to 32, Finnhub wire three per round). Writer may quote packed policy excerpts only.

**Generation rules**

- Temperature low; structured JSON out = the §10.1 sections **plus** the backward-compat fields `{headline, abstract, conclusions, expect, live_md}` (Live reads `headline` / `live_md` / `expect`). `macro_md` / `market_md` / `near_term_md` are legacy and filled from the deep sections. Field list: `agent/brief.py`
- `live_md` is the short Live slice (2–4 sentences). Outlook keeps the long sections. No second writer job and no Live-time LLM.
- System prompt: *only narrate pack fields; prefer judgment (including co_moves / outliers / watch / policy_comms) and policy_items; if a field is missing, say unavailable; not a trading signal; use pack YoY/bp, never raw CPI/PCE indexes as percents; do not invent a hike date or a mechanism those fields do not support*
- Post-check: every ticker and every `%` / yield in the output must appear in the pack; CPI YoY and weekly claims must be covered when present; §10.1 fields must pass `validate_brief_fields` (length, sequence, levels, scenario outcomes) — otherwise fail the job and keep yesterday’s report (`agent/citations.py`)
- Prompt version stored on the row
- Opportunities: one memo schema `{why_scored, what_10q_changed, invalidation, caveats}` per top name, packed from desk metrics. The UI shows the stored memo; a browser-built desk summary is only the fallback when no memo exists. `what_10q_changed` is `unavailable` until filing excerpts exist; do not ask the model to invent a 10-Q change
- Later recommendation cards: three zones (header, desk snapshot, book impact if holdings exist). Python owns the snapshot numbers. No entry/target/stop on the card. No F-score or Z in the pack. Citation check still gates prose.

**Do not** give the model tools to fetch live prices. Do not wrap LangChain. Call `anthropic` / `google-genai`, not raw HTTP.

### 10.1 Outlook narrative structure

The Outlook brief must provide structured, actionable analysis — not merely event narration. The following sections are required in the JSON output and markdown rendering:

**Core sections (required):**

- `tldr`: 1-2 sentence synthesis of regime + primary catalyst + market direction. Not a summary, a takeaway.
- `what_happened`: 3-5 sentences explaining yesterday's cross-asset move as a mechanism. Which asset led? What followed? Use packed `co_moves` and `outliers` to identify rotation/deleveraging/carry stories. Numbers are evidence for causality.
- `current_positioning`: 3-4 sentences on where key spreads (2s10s, HY-IG, DXY, breakevens, fed_vs_2y_bp, gold, EM FX if present) sit relative to recent ranges. Use `judgment.tensions` to frame fragility. Include specific levels and cross-asset signals (e.g., gold rallying with equities = fiscal hedge, not flight-to-quality).
- `drivers`: 3-5 sentences distinguishing scheduled events (`watch.role=printed`) from ongoing forces (odds shifts, geopolitical premium, liquidity conditions, curve dynamics). If the move preceded the catalyst, say so.

**Scenario planning (required):**

- `watch_today`: Array of structured scenarios for each `watch.role=next` catalyst. Each includes `{catalyst, outcome_bullish, outcome_bearish, threshold}`. Branching logic: if CPI > consensus, what happens to 2Y vs 10Y? To equities? Use `judgment.invalidation` to bound scenarios.
- `invalidation`: Explicit triggers that would break the current read. Include thresholds (e.g., "10Y breaking 4.80% sustained" or "payrolls < 150k with rising claims"). Use packed `judgment.invalidation` + extend with market-structure triggers.

**Deep sections (required, 4-6 sentences each):**

- `macro_deep`: Curve (2s10s, real_10y, fed_vs_2y_bp), inflation gap (breakeven_10y vs CPI/PCE YoY), employment (PAYEMS print_change, UNRATE, ICSA weekly), FX & commodities (DXY direction, gold vs real yields, oil for inflation/geopolitics, copper for industrial demand), fiscal (GFDEGDQ188S), global context (ECB/BOJ/PBOC rates, major international indices if diverging). Narrate regime, not just levels.
- `market_deep`: Risk-On score + factors, HY vs IG (OAS), odds top_outcome with implied_yes, cross-asset positioning (DXY transmission to EM/commodities/carry), RRG quadrant shifts, international divergence (EEM, Nikkei, DAX, HSI vs SPY). Contrast front-end (DGS2/Fed odds) with long-end (DGS10/DGS30/breakevens). Explain what the market is pricing.
- `policy_deep`: Synthesize `policy_comms` (stance, speaker, tensions) and `policy_items` excerpts. What is the Fed/ECB/BOJ watching? Where is the next inflection? Use packed odds to quantify market expectations.
- `geopolitical_deep`: (optional, only if relevant) Energy infrastructure (oil supply/demand, refining capacity, natural gas/LNG), trade policy (active tariff disputes, supply chain shifts), geopolitical risk premium (conflicts affecting shipping/commodities/safe havens). Systematic approach: use news items, Fed/Treasury commentary, cross-asset correlations. Distinguished structural vs transient risk. Omit if not market-relevant.

**Meta (required for backward compat):**

- `conclusions`: Three bullets (Printed / Tape / Next) for audit trail. Keep existing logic.
- `calendar`: Structured array with `{date, time, event, consensus, prior, source}` for next sessions' tests.

**Rendering principles:**

1. Synthesis over narration: explain mechanisms, not just report numbers
2. Cross-asset connections: how does policy affect markets affect economy?
3. Forward scenarios: give the reader branching outcomes with explicit thresholds
4. Hierarchical structure: TL;DR → What Happened → Drivers → Watch Today → Deep Dive → Invalidation
5. Actionability: every section answers "so what?" for a market professional

**Citation rules remain:** every ticker, `%`, and yield must appear in the pack. New fields (`tldr`, `what_happened`, `current_positioning`, `drivers`, `watch_today`) must pass the same citation checks as existing fields.

---

## 11. API

Screen-shaped. Every payload includes `as_of` and stale flags. Shapes in `api/schemas.py`.

```text
GET /live
GET /outlook?date=
GET /dynamics
GET /ideas
GET /ticker/{ticker}
GET /compare?tickers=A,B,...
GET /watchlist
POST /watchlist  DELETE /watchlist/{ticker}
GET /portfolio  PUT /portfolio                      (contracted 2026-11-08)
POST /portfolio/holdings  PATCH|DELETE /portfolio/holdings/{ticker}
GET /portfolio/what-if?ticker=&amount=
GET /thesis/{ticker}  PUT /thesis/{ticker}  POST /thesis/{ticker}/evidence|close
GET /search?q=
GET /freshness
GET /health
```

`GET /ideas` returns every valuation member with a `status` (`ranked` / `excluded` / `no_score`), its score sleeves, its exclusion rules and the named desk-metric fields (`fcf_yield`, `nd_ebitda`, `accrual`); filtering and sorting happen in the browser. `GET /ticker/{ticker}` gains a `summary` block (the seven pre-trade rows and the risk flags). Book and thesis writes are operator input, like the watchlist; market data is still written only by jobs. The what-if is a read-time computation on stored rows and writes nothing. `GET /recommendations`, `GET /gems`, and `GET /portfolio/plan` are contracted; do not add them until that phase. No GraphQL.

---

## 12. As-built gaps

These are contracted or sketched and are **not** implemented. Do not add them unless this file is updated first (pull the item out of this list into the current phase).

**Pulled in and shipped (2026-10-31 → 2026-11-03, PRs #17–#21):** peer comps on the Ticker page and the FRED credit curve (1.10), equity-implied credit bucket (1.11), Yahoo option chains + vol indices + Cboe put/call (1.12), Kalshi index ranges + CFTC positioning (1.13), street EPS revisions + FINRA short interest (1.14). Order and checks: `decision_layer_plan.md`.

**Decision layer (next phases)**

- No Form 4 ingest; omit the insider column (code may still stub 0.5 — do not display it)
- No `filing_index` / `filing_excerpt` (Item 1A / Item 7). Still no `financial_fact` / `raw_payload` warehouse. Memo 10-Q field stays `unavailable`
- **Pulled in 2026-11-08 (not shipped):** Ticker pre-trade read + risk flags, SBC-adjusted cash, debt maturities, earnings calendar for every stored name, Book with pre-trade risk and what-if, theses with triggers, reverse DCF. Order: `decision_layer_plan.md` "Pre-trade plan"
- No constrained optimizer / rebalance plan (Phase 3b)
- No Gems universe membership or Yahoo gems ingest (`is_gem_candidate` on `quant_score` is a flag only)
- No recommendation rows or three-zone cards
- No 13F institutional accumulation
- Piotroski / Altman are **out of product** — do not pull them back in as UI, rank, or pack fields

**Still out**

- No Alpaca quote adapter
- No in-process scheduler
- Pi host is allowed later (same compose); not a current task
- Redis / GraphQL / extra fundamental vendors

---

## 13. Engineering standards

- One adapter per vendor; canonical Pydantic in, SQL out
- Idempotent upserts; jobs safe to re-run
- No vendor I/O in request handlers except watchlist / Book “add ticker”
- Log `job_run` always
- Types: `NUMERIC` for ranks; `float` only inside numpy then cast back
- Tests: adapter fixtures, upsert uniqueness, Risk-On bounds, pack citation checker
- UI: dark, green/red only for signed changes, density over decoration
- Comments only when the finance formula is non-obvious

---

## 14. What “good” looks like

A weekday morning you open Outlook and see the structured brief (TL;DR first) whose sources table matches Postgres. CPI/PCE are YoY/MoM with print dates, not index levels. 10Y, 2s10s, breakevens, real yields, and funds-vs-2Y are pack facts. Live 10Y and sector tape agree with Yahoo delayed. Dynamics does not claim a leader that lead-lag says is same-day. Valuation percentiles match a spot-check of EV/EBITDA vs history; FCF yield and ND/EBITDA on that row match TTM ÷ EV. Opportunities #1 is cheap-or-improving **and** not a collapsing-EBITDA trap, readable from EV/EBITDA, 5y %ile, FCF yield, ND/EBITDA, and EBITDA 1y — no F-score or Z on the row. Watchlist charts are TradingView. Nothing required a web search by the model.
