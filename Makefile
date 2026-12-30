.PHONY: update update-full prune db migrate seed yahoo yahoo-watch fred poly dynamics regime news finnhub-news fed-rss calendar pack outlook outlook-manual sec sec-rebuild sec-profile yahoo-val small-caps foreign strategies validate-turnaround valuation quant scores risk credit options cboe cboe-backfill kalshi cftc cftc-backfill finra finra-backfill estimates memos intraday backfill dump restore api web test

db:
	docker compose up -d db

migrate:
	.venv/bin/alembic upgrade head

seed:
	.venv/bin/python -m jobs.seed_tape

update:
	.venv/bin/python -m jobs.update

update-full:
	.venv/bin/python -m jobs.update --full

yahoo:
	.venv/bin/python -m jobs.ingest_yahoo

fred:
	.venv/bin/python -m jobs.ingest_fred

poly:
	.venv/bin/python -m jobs.ingest_polymarket

dynamics:
	.venv/bin/python -m jobs.compute_dynamics

regime:
	.venv/bin/python -m jobs.compute_regime

news:
	.venv/bin/python -m jobs.ingest_news

finnhub-news:
	.venv/bin/python -m jobs.ingest_finnhub_news

fed-rss:
	.venv/bin/python -m jobs.ingest_fed_rss

calendar:
	.venv/bin/python -m jobs.ingest_calendar

pack:
	.venv/bin/python -m jobs.build_pack

outlook:
	.venv/bin/python -m jobs.generate_outlook

outlook-manual:
	@echo "💡 Manual Outlook generation via Cursor skill"
	@echo ""
	@echo "In Cursor Chat, run:"
	@echo "  /generate-outlook-manual"
	@echo ""
	@echo "Use when:"
	@echo "  - High-severity anomalies detected"
	@echo "  - Regime classification changed"
	@echo "  - Automated output needs better reasoning"
	@echo ""

sec:
	.venv/bin/python -m jobs.ingest_sec

sec-rebuild:
	.venv/bin/python -m jobs.ingest_sec --rebuild

sec-profile:
	.venv/bin/python -m jobs.ingest_sec_profile --resume

yahoo-val:
	.venv/bin/python -m jobs.ingest_yahoo --universe valuation

small-caps:
	.venv/bin/python -m jobs.build_small_caps

foreign:
	.venv/bin/python -m jobs.ingest_foreign

strategies:
	.venv/bin/python -m jobs.compute_strategies

validate-turnaround:
	.venv/bin/python -m jobs.validate_strategy turnaround

prune:
	.venv/bin/python -m jobs.prune_valuation

valuation:
	.venv/bin/python -m jobs.compute_valuation

quant:
	.venv/bin/python -m jobs.compute_quant

scores:
	.venv/bin/python -m jobs.compute_scores

risk:
	.venv/bin/python -m jobs.compute_risk

credit:
	.venv/bin/python -m jobs.compute_credit

options:
	.venv/bin/python -m jobs.ingest_options

cboe:
	.venv/bin/python -m jobs.ingest_cboe

cboe-backfill:
	.venv/bin/python -m jobs.ingest_cboe --backfill

kalshi:
	.venv/bin/python -m jobs.ingest_kalshi

cftc:
	.venv/bin/python -m jobs.ingest_cftc

cftc-backfill:
	.venv/bin/python -m jobs.ingest_cftc --backfill

finra:
	.venv/bin/python -m jobs.ingest_finra

finra-backfill:
	.venv/bin/python -m jobs.ingest_finra --backfill

estimates:
	.venv/bin/python -m jobs.ingest_estimates

memos:
	.venv/bin/python -m jobs.generate_memos --template

yahoo-watch:
	.venv/bin/python -m jobs.ingest_yahoo --universe watchlist

intraday:
	.venv/bin/python -m jobs.ingest_intraday

backfill:
	.venv/bin/python -m jobs.backfill yahoo --resume

dump:
	bash scripts/pg_dump.sh

restore:
	bash scripts/pg_restore.sh $(DUMP)

api:
	.venv/bin/uvicorn api.main:app --reload --port 8000

web:
	npm --prefix web run dev

test:
	.venv/bin/pytest
