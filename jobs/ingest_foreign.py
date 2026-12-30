"""Universe E: prices and quarters of the curated foreign listings (Northstar §7).

The yaml list decides membership. Everything stays in the listing currency and is labeled
vendor data; nothing here writes `metric_ttm`, which the US desk reads as dollars.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from ingest.yahoo import YahooClient
from ingest.yahoo.errors import YahooError
from ingest.yahoo.parse import open_session
from ingest.yahoo.statements import discrete_quarters, reports_half_years
from jobs.price_history import CHART_RANGE
from jobs.runtime import tracked_job
from store.canonical import DailyBar, QuarterlyStatement, StockSplit
from store.catalog import CatalogInstrument, ForeignConfig, ForeignListing, load_universes
from store.engine import session_scope
from store.repos import (
    add_vendor_quarters,
    instrument_by_ticker,
    replace_membership,
    upsert_daily_bars,
    upsert_instrument,
    upsert_stock_splits,
    upsert_universe,
)

log = logging.getLogger("jobs.ingest_foreign")
JOB_NAME = "ingest_foreign"
UNIVERSE = "foreign"


class ListingSkipped(Exception):
    """Yahoo answered, and the answer breaks a rule of the list."""


@dataclass(frozen=True)
class Download:
    bars: list[DailyBar]
    splits: list[StockSplit]
    quarters: list[QuarterlyStatement]


@dataclass
class ForeignReport:
    bars: int = 0
    quarters: int = 0
    stored: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    def as_meta(self) -> dict[str, object]:
        return {
            "stored": self.stored,
            "bar_rows": self.bars,
            "quarters_written": self.quarters,
            "skipped": self.skipped,
            "failures": self.failures,
            "source": "yahoo",
        }


class ForeignListingSync:
    def __init__(
        self,
        catalog: ForeignConfig,
        yahoo: YahooClient,
        *,
        now: datetime,
        session_factory: Callable[[], AbstractContextManager[Session]] = session_scope,
    ) -> None:
        self._catalog = catalog
        self._yahoo = yahoo
        self._now = now
        self._session = session_factory

    def run(self) -> ForeignReport:
        report = ForeignReport()
        unanswered: list[ForeignListing] = []
        for listing in self._catalog.listings:
            try:
                download = self._download(listing)
            except ListingSkipped as exc:
                report.skipped.append(f"{listing.ticker}: {exc}")
            except (YahooError, ValueError) as exc:
                log.warning("%s failed: %s", listing.ticker, exc)
                report.failures.append(f"{listing.ticker}: {exc}")
                unanswered.append(listing)
            else:
                self._store(listing, download, report)
        self._set_members(report.stored, unanswered)
        return report

    def _download(self, listing: ForeignListing) -> Download:
        bars, splits = self._yahoo.fetch_history(listing.ticker, range_=CHART_RANGE)
        meta = self._yahoo.chart_meta(listing.ticker)
        _same_currency("price", meta.get("currency"), listing)
        # The update runs before the US open, when Europe is trading: that price is no close.
        unfinished = open_session(meta, self._now)
        bars = [bar for bar in bars if unfinished is None or bar.date < unfinished]
        sent = self._yahoo.fetch_quarterly_statements(listing.ticker)
        if not sent:
            raise ValueError("no quarterly statements")
        for currency in {item.currency for item in sent}:
            _same_currency("statement", currency, listing)
        quarters = discrete_quarters(sent)
        if not quarters:
            if reports_half_years(sent):
                raise ListingSkipped("reports half-years, not quarters")
            raise ValueError("too few quarters")
        return Download(bars, splits, quarters)

    def _store(self, listing: ForeignListing, download: Download, report: ForeignReport) -> None:
        with self._session() as session:
            known = instrument_by_ticker(session, listing.ticker)
            if known is not None and known.currency not in (None, listing.currency):
                # New quarters in one currency next to old ones in another would be compared.
                report.skipped.append(f"{listing.ticker}: history is stored in {known.currency}")
                return
            instrument = upsert_instrument(
                session,
                CatalogInstrument(
                    ticker=listing.ticker,
                    yahoo=listing.ticker,
                    name=listing.name,
                    exchange=listing.exchange,
                    currency=listing.currency,
                ),
            )
            session.flush()
            report.bars += upsert_daily_bars(session, instrument.id, download.bars)
            upsert_stock_splits(session, instrument.id, download.splits)
            report.quarters += add_vendor_quarters(
                session, instrument.id, download.quarters, seen_on=self._now.date()
            )
        report.stored.append(listing.ticker)

    def _set_members(self, stored: Sequence[str], unanswered: Sequence[ForeignListing]) -> None:
        """A name leaves when the list or a rule drops it, never because Yahoo did not answer."""
        with self._session() as session:
            universe = upsert_universe(session, UNIVERSE, self._catalog.description)
            session.flush()
            tickers = [*stored, *(item.ticker for item in unanswered)]
            found = [instrument_by_ticker(session, ticker) for ticker in tickers]
            replace_membership(session, universe.id, [item.id for item in found if item])


def _same_currency(what: str, sent: str | None, listing: ForeignListing) -> None:
    if not sent:
        raise ValueError(f"no {what} currency on Yahoo")
    if sent != listing.currency:
        raise ListingSkipped(f"{what} in {sent}, listed as {listing.currency}")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("yfinance").setLevel(logging.WARNING)
    try:
        with tracked_job(JOB_NAME) as run, YahooClient() as yahoo:
            report = ForeignListingSync(
                load_universes().foreign, yahoo, now=datetime.now(UTC)
            ).run()
            run.rows = report.bars + report.quarters
            run.extra = report.as_meta()
            log.info(
                "ingest_foreign stored=%s bars=%s quarters=%s skipped=%s failures=%s",
                len(report.stored),
                report.bars,
                report.quarters,
                report.skipped,
                report.failures,
            )
            if report.failures and not report.stored:
                run.fail("no listing was updated", rows=0, extra=report.as_meta())
                raise SystemExit(1)
    except Exception:
        log.exception("ingest_foreign failed")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
