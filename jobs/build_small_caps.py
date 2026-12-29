"""Rebuild universe `small_cap`: SEC filings first, then Yahoo prices for the survivors."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from analytics.small_cap import Filer, ScreenReport, SmallCapScreen
from ingest.sec.client import CompanyFactsArchive, SecClient
from ingest.sec.errors import SecParseError
from ingest.sec.parse import (
    deposits_held,
    ttm_from_facts,
    ttm_history_from_facts,
    yahoo_symbol,
)
from ingest.sec.quarters import QuarterHistory
from ingest.yahoo import YahooClient
from ingest.yahoo.errors import YahooError, YahooHttpError
from jobs.ingest_sec import one_ticker_per_cik, write_facts
from jobs.runtime import tracked_job
from store.canonical import DailyBar, SecTicker, StockSplit
from store.catalog import CatalogInstrument, load_universes
from store.engine import session_scope
from store.repos import (
    instruments_in_universe,
    latest_ttm_as_of,
    replace_membership,
    upsert_daily_bars,
    upsert_instrument,
    upsert_stock_splits,
    upsert_universe,
)
from store.settings import settings

log = logging.getLogger("jobs.build_small_caps")
JOB_NAME = "build_small_caps"
UNIVERSE = "small_cap"
CHART_RANGE = "5y"
# Above this share of failed price requests the stored membership is left as it was.
MAX_FAILURE_SHARE = 0.05


@dataclass(frozen=True)
class Candidate:
    listing: SecTicker
    filer: Filer


class SmallCapBuild:
    def __init__(
        self,
        archive: CompanyFactsArchive,
        yahoo: YahooClient,
        screen: SmallCapScreen,
    ) -> None:
        self._archive = archive
        self._yahoo = yahoo
        self._screen = screen
        self.report = ScreenReport()
        self.failures: list[str] = []

    def candidates(self, listed: Sequence[SecTicker]) -> Iterator[Candidate]:
        for item in listed:
            try:
                payload = self._archive.load(item.cik)
                filer = self._filer(payload) if payload else Filer(None)
            except (SecParseError, ValueError) as exc:
                self.failures.append(f"{item.ticker}: {exc}")
                continue
            if self.report.passes(self._screen.filing_gap(filer)):
                yield Candidate(item, filer)

    def members(self, candidates: Sequence[Candidate], current: dict[str, int]) -> list[int]:
        """Store every name that passes the price rules and return the ids.

        A current member whose price request fails stays: no answer is not a reason to drop it.
        """
        ids: list[int] = []
        unanswered = 0
        for index, item in enumerate(candidates, start=1):
            listing = item.listing
            try:
                bars, splits = self._yahoo.fetch_history(
                    yahoo_symbol(listing.ticker), range_=CHART_RANGE
                )
            except (YahooError, ValueError) as exc:
                if isinstance(exc, YahooHttpError) and exc.status_code == 429:
                    raise RuntimeError(f"Yahoo rate limited after {index - 1} names") from exc
                self.failures.append(f"{listing.ticker}: {exc}")
                unanswered += 1
                if listing.ticker in current:
                    ids.append(current[listing.ticker])
                continue
            if self.report.passes(self._screen.price_gap(self._shares(item, splits), bars, splits)):
                ids.append(self._store(listing, bars, splits))
            if index % 50 == 0:
                log.info("small caps %s/%s kept=%s", index, len(candidates), len(ids))
        if unanswered > MAX_FAILURE_SHARE * len(candidates):
            raise RuntimeError(f"{unanswered} of {len(candidates)} price requests failed")
        return ids

    def _filer(self, payload: dict) -> Filer:
        latest = ttm_from_facts(payload, require_quarters=True)
        if self._screen.size_gap(latest) is not None:
            return Filer(latest)
        assert latest is not None  # size_gap names the missing case
        return Filer(
            latest,
            tuple(QuarterHistory(payload).versions()),
            deposits_held(payload, latest.as_of),
        )

    def _shares(self, item: Candidate, splits: Sequence[StockSplit]) -> list[tuple[date, float]]:
        """Filed share counts. The history is slow to read and only a split needs it."""
        latest = item.filer.latest
        rows = [latest] if latest is not None else []
        if splits and latest is not None:
            payload = self._archive.load(item.listing.cik) or {}
            older = ttm_history_from_facts(payload, require_quarters=True)
            rows = [*(row for row in older if row.as_of < latest.as_of), latest]
        return [(row.as_of, float(row.shares)) for row in rows if row.shares]

    def _store(self, listing: SecTicker, bars: list[DailyBar], splits: list[StockSplit]) -> int:
        payload = self._archive.load(listing.cik)
        assert payload is not None  # it passed the filing rules
        metric = ttm_from_facts(payload, require_quarters=True)
        with session_scope() as session:
            instrument = upsert_instrument(
                session,
                CatalogInstrument(
                    ticker=listing.ticker,
                    yahoo=yahoo_symbol(listing.ticker),
                    name=listing.name,
                    asset_class="equity",
                    exchange=listing.exchange,
                    cik=listing.cik,
                ),
            )
            session.flush()
            stored = latest_ttm_as_of(session, instrument.id, source="sec")
            # A name asked for directly can be ahead of the bulk file; never roll it back.
            if stored is None or (metric is not None and metric.as_of >= stored):
                write_facts(session, instrument.id, payload, metric)
            upsert_daily_bars(session, instrument.id, bars)
            upsert_stock_splits(session, instrument.id, splits)
            return int(instrument.id)


def build(*, zip_path: str | None = None, limit: int | None = None, dry_run: bool = False) -> dict:
    catalog = load_universes()
    config = catalog.small_cap
    if not settings.sec_user_agent.strip():
        raise RuntimeError("SEC_USER_AGENT is missing")
    with SecClient(settings.sec_user_agent) as sec:
        listed = one_ticker_per_cik(sec.fetch_tickers(exchanges=config.exchanges))
        path = Path(zip_path) if zip_path else sec.ensure_facts_zip()
    with session_scope() as session:
        larger = {item.cik for item in instruments_in_universe(session, "valuation")}
        current = {item.ticker: item.id for item in instruments_in_universe(session, UNIVERSE)}
    listed = sorted((i for i in listed if i.cik not in larger), key=lambda item: item.ticker)

    ids: list[int] = []
    with CompanyFactsArchive(path) as archive, YahooClient() as yahoo:
        run = SmallCapBuild(archive, yahoo, SmallCapScreen(config))
        candidates = list(run.candidates(listed))
        log.info("small caps: %s of %s pass the filing rules", len(candidates), len(listed))
        if not dry_run:
            ids = run.members(candidates[:limit], current)
    if not dry_run and limit is None:
        if not ids:
            raise RuntimeError("no small cap passed; membership left as it was")
        with session_scope() as session:
            universe = upsert_universe(session, UNIVERSE, config.description)
            session.flush()
            replace_membership(session, universe.id, ids)
    return {
        "listed": len(listed),
        "candidates": len(candidates),
        "members": len(ids),
        "left": len(set(current.values()) - set(ids)) if limit is None and not dry_run else 0,
        "out": dict(run.report.out),
        "failures": run.failures,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", dest="zip_path", help="Path to an existing companyfacts.zip")
    parser.add_argument("--limit", type=int, help="Price only the first N; keep membership.")
    parser.add_argument("--dry-run", action="store_true", help="Filing rules only; no writes.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    for name in ("httpx", "httpcore", "yfinance", "analytics.splits"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        with tracked_job(JOB_NAME) as run:
            result = build(zip_path=args.zip_path, limit=args.limit, dry_run=args.dry_run)
            run.rows = result["members"]
            run.extra = {**result, "dry_run": args.dry_run, "limit": args.limit}
            log.info("build_small_caps %s", {**result, "failures": len(result["failures"])})
    except Exception:
        log.exception("build_small_caps failed")
        raise SystemExit(1) from None


if __name__ == "__main__":
    sys.exit(main())
