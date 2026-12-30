# System map

As-built orientation for Market Agent (Sector Panel). Product contract: [northstar.md](northstar.md). Job runbook: [pipelines.md](pipelines.md).

```text
config yaml  +  vendor APIs
        ↓
   ingest jobs  →  PostgreSQL  →  compute jobs  →  PostgreSQL
                                      ↓
                              evidence pack / brief
                                      ↓
                         FastAPI (read)  →  Next.js
```

Canonical examples: `ingest/yahoo/client.py`, `ingest/fred/client.py`, `jobs/ingest_yahoo.py`, `store/repos.py`, `api/live.py`, `web/lib/api.ts`, `agent/outlook.py`.

Add types + fetchers in `web/lib/api.ts` to match `api/schemas.py` before new UI. `api/` must not import `ingest`.

---

## Surfaces

| Surface | Writers | Tables | API | UI |
|---------|---------|--------|-----|----|
| Live | `seed_tape`, `ingest_yahoo`, `ingest_fred`, `ingest_polymarket`, `compute_regime` (read-time: calendar + stored outlook slice + drivers + regime + net liquidity + anomalies) | `instrument`, `universe_member`, `bar_daily`, `quote_latest`, `macro_observation`, `odds_snapshot`, `event_item`, `outlook_report`, `regime_snapshot` | `GET /live`, `GET /health` | `web/app/page.tsx` → `LiveTape.tsx` |
| Dynamics | `compute_dynamics` | `rrg_point`, `return_stats` | `GET /dynamics` | `web/app/dynamics/page.tsx` → `DynamicsView.tsx` |
| Outlook | `ingest_news`, `ingest_finnhub_news`, `ingest_fed_rss`, `ingest_calendar`, `build_pack`, `generate_outlook` (automated: SDK writer, Anthropic first if keyed) or `generate-outlook-manual` skill (manual: coding agent) | `news_item`, `event_item`, `policy_item`, `evidence_pack`, `outlook_report` | `GET /outlook` | `web/app/outlook/page.tsx` → `OutlookView.tsx` (TL;DR + §10.1 sections, legacy macro / market / near-term fallback, snapshot) |
| Valuation | `ingest_sec` (SEC companyfacts; Yahoo quarterly statements for the curated foreign filers in `config/universes.yaml`), `ingest_yahoo --universe valuation`, `prune_valuation` (drops members whose bars stopped), `compute_valuation` (skips curated banks) | `metric_ttm` (`source` sec / yahoo), `metric_quarter` (dated versions, not on screen yet), `metric_fy`, `stock_split`, `valuation_daily`, `universe_member` (valuation) | `GET /ideas` (`ttm_source` per row) | Ideas page (row below) |
| Bank read | (reads) `metric_ttm.net_income` / `equity` + latest close, for curated banks (`bank: true`) | — | `bank` block on `GET /ticker/{ticker}`; the EV desk is blank for banks | Bank valuation panel in `TickerView.tsx` |
| Ratio snapshot | `compute_quant` (after `ingest_sec` + Yahoo valuation closes) | `quant_score` (gem flag + ratios; legacy F/Z columns NULL) | `GET /health` counts only | none — grid reads TTM + valuation, not F/Z |
| Sector / risk | `ingest_sec_profile` (SIC → `config/sic_sectors.yaml`), `compute_risk` | `instrument.sector` / `industry`, `risk_stats` | `GET /ticker/{ticker}`, `GET /compare` | Ticker / Compare pages |
| Ticker | (reads) bars, `metric_ttm`, `metric_fy`, `valuation_daily` (members only), `opportunity_score`, `risk_stats`, `event_item`, `news_item` | — | `GET /ticker/{ticker}` (404 if not stored) | `web/app/t/[ticker]/page.tsx` → `TickerView.tsx` |
| Foreign listings | `ingest_foreign` (`foreign.listings` in `config/universes.yaml`) | `bar_daily`, `metric_quarter` (`source` yahoo), `instrument.currency` | `quarters` block and `identity.currency` on `GET /ticker/{ticker}`; no peers, credit or pre-trade read | Quarters table in `TickerView.tsx` |
| Pre-trade read | (reads) the finished `GET /ticker` blocks, sector members, `score_exclusion`, FRED DGS10, `config/risk_flags.yaml` | — | `summary` and `pe` on `GET /ticker/{ticker}`; `pe` on `GET /compare` | `PreTradeRead.tsx` above the collapsible sections |
| Peers | (reads) `valuation_daily` + latest TTM for same-sector valuation members, `risk_stats`, adjusted closes (1y return), `opportunity_score` | — | `peers` block on `GET /ticker/{ticker}` (10 nearest by log market cap, sector medians, scatter points) | `PeersPanel.tsx`, `PeerScatter.tsx` |
| Credit curve | `ingest_fred` (ICE BofA OAS + effective yield AAA…CCC, `BAA10Y`, `NFCI`, `STLFSI4`; the rating buckets, `DGS1` and `BAA10Y` carry `in_pack: false`, NFCI / STLFSI4 do enter the writer pack) | `macro_observation` | `GET /credit/curve` | `CreditCurvePanel.tsx` on the Ticker page |
| Implied credit | `compute_credit` (bars, `metric_ttm` liabilities, FRED DGS1 + rating OAS, `config/credit_calibration.yaml`) | `credit_implied`, `credit_anchor` | `credit` block on `GET /ticker/{ticker}` (stored row, else read-time on the stored ladder) | `CreditImpliedPanel.tsx`; implied bucket ringed on `CreditCurvePanel` |
| Options read | `ingest_options` (Yahoo chains, scope in Northstar §6; FRED DGS3MO; adjusted closes for 1y realized vol) | `option_chain_snapshot` (with our Black-Scholes IV), `option_stats` | `options` block on `GET /ticker/{ticker}` (stats, ATM IV by expiry, smile nearest 30d, IV rank after 252 sessions) | `OptionsPanel.tsx` on the Ticker page |
| Kalshi | `ingest_kalshi` (`config/kalshi_series.yaml`) | `odds_snapshot` (`source = kalshi`, same slot names as Polymarket where they pair) | `ranges` and `odds[].alt` on `GET /live` | `OddsPanel` in `LiveTape.tsx` (index close rows; "Kalshi, same outcome" line) |
| Street | `ingest_finra` (all stored instruments), `ingest_estimates` (watchlist ∪ top 25); SEC shares from `metric_ttm` | `short_interest`, `eps_revision` | `street` block on `GET /ticker/{ticker}` | `StreetPanel.tsx` on the Ticker page |
| Positioning | `ingest_cftc` (`config/cftc_contracts.yaml`) | `cot_position` | `GET /positioning` | `PositioningPanel.tsx` on Dynamics |
| Market options | tape vol indices (^VIX9D, ^VIX, ^VIX3M, ^VVIX, ^SKEW via `ingest_yahoo`), `ingest_cboe` | `bar_daily`, `options_market_stats` | `GET /options/market` | `MarketOptionsPanel.tsx` on Dynamics |
| Compare | same per-name blocks + pairwise corr on 1y adjusted returns + rebased 1y overlay | — | `GET /compare?tickers=A,B,…` (2–6; unknown → `missing`) | `web/app/compare/page.tsx` → `CompareView.tsx` (reuses `RelativeOverlay`, `CorrHeatmap`) |
| Freshness | read-time only: latest stored date per domain vs the last ET session (no holiday calendar) | `quote_latest`, `bar_daily` (SPY), `macro_observation` (DGS10), `job_run` (`ingest_sec`, `meta.facts_as_of`), `metric_ttm`, `opportunity_score`, `rrg_point`, `outlook_report` | `GET /freshness` | `FreshnessStrip` in `AppChrome.tsx` (every page) |
| Ideas (scores) | `compute_scores`, `generate_memos` | `opportunity_score`, `score_exclusion`, `opportunity_memo` | `GET /ideas` (`api/ideas.py` `IdeasBoard`: every valuation member with status ranked / excluded / no_score) | `web/app/ideas/page.tsx` → `IdeasView.tsx` (Shortlist / All / Excluded; EV/EBITDA, 5y %ile, FCF yield, ND/EBITDA, EBITDA 1y, 12-1, trap, accrual badge, `*` = vendor quarters; detail panel → sleeves, stored memo or desk summary, exclusion rules). `/valuation` and `/opportunities` redirect to `/ideas` |
| Watchlist | `ingest_yahoo --universe watchlist`, `ingest_intraday`, `jobs/watchlist_add.py` (from `POST /watchlist`) | `universe_member` (watchlist), `quote_latest`, `bar_daily`, `bar_intraday` | `GET/POST /watchlist`, `DELETE /watchlist/{ticker}`, `GET /search` | `web/app/watchlist/page.tsx` → `WatchlistView.tsx` |

`jobs/backfill.py` re-runs Yahoo / intraday / FRED with the same upserts. Every job writes `job_run`.

Read-time (no extra tables): Risk-On and outliers/co-moves in `GET /live` (`analytics/risk_on.py`, `analytics/drivers.py`); correlation / lead-lag in `GET /dynamics` (`analytics/corr.py`). All read stored daily closes / FRED. Live also mounts today’s `event_item` rows and the stored Outlook `headline` / `live_md` / `expect`. Live additionally surfaces the latest stored `regime_snapshot`, read-time net liquidity (`analytics/macro_pack.compute_net_liquidity`), read-time anomalies (`analytics/anomaly_detect.py`), the international `intl_section` tape quotes (`config/universes.yaml` → `live.intl_section`), and same-day Treasury yields from `live.yields_section` (Yahoo ^IRX/^FVX/^TNX/^TYX, move in bp). The pack carries the same rows as `yields_live`. Outside the cash session the pack also carries `extended_hours`: pre/post-market gaps from `bar_intraday` (5m, `ingest_intraday`) against the last daily close.

Analytics (no vendor I/O): `analytics/risk_on.py`, `rrg.py`, `valuation.py`, `scores.py`, `desk.py` (FCF yield, ND/EBITDA, accrual, interest coverage, share change, financing gap), `technicals.py`, `risk.py`, `sectors.py`, `quant.py`, `corr.py`, `returns.py`, `drivers.py`, `regime_detect.py`, `anomaly_detect.py`, `macro_pack.py` (pack rows + net liquidity), `outlook_judgment.py` (pack `judgment`), `lookback.py` (shared date helpers). Writer: `agent/pack.py`, `outlook.py`, `memos.py`, `citations.py`, `prompts.py`.

---

## Catalogs

Edit yaml, not code, for lists:

| File | Used by |
|------|---------|
| `config/universes.yaml` | seed, Yahoo universes, Live header, valuation floor |
| `config/fred_series.yaml` | FRED ingest + Live insight templates + Outlook pack views |
| `config/polymarket_slugs.yaml` | odds slots + match rules (ingest rotates Gamma slugs) |
| `config/news_queries.yaml` | Google News ingest (queries, `freshness_days`) |
| `config/news_sources.yaml` | read-time headline selection: publisher tiers, blocked publishers, junk title patterns (`analytics/news_rank.py`) |
| `config/catalysts.yaml` | FOMC / CPI / PCE / NFP / GDP / JOLTS / speeches / minutes / Beige Book / ISM / Treasury / central banks / elections |

---

## Gaps vs contract

See Northstar §12. Ideas shows named desk metrics (EV/EBITDA, 5y %ile, FCF yield, ND/EBITDA, trap, accrual). F-score / Z are not computed (legacy columns NULL). No Book, Gems tab, Form 4, or filing excerpts. Insider stub is `0.5` in code — omit from the UI. No scheduler (`make update` / `make update-full`) or Alpaca.
