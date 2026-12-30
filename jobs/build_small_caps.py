"""Rebuild universe `small_cap`: SEC filings first, then Yahoo prices for the survivors."""

from __future__ import annotations

import argparse
import logging
import sys
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from analytics.small_cap import Filer, ScreenReport, SmallCapScreen
from ingest.sec.client import ZIP_MAX_AGE, CompanyFactsArchive, SecClient
from ingest.sec.errors import SecParseError
from ingest.sec.parse import (
    deposits_held,
    files_domestic_forms,
    ttm_from_facts,
    ttm_history_from_facts,
    yahoo_symbol,
)
from ingest.sec.quarters import QuarterHistory
from ingest.yahoo import YahooClient
from ingest.yahoo.errors import YahooError, YahooHttpError, YahooParseError
from jobs.ingest_sec import BULK_BUILD_MARGIN, one_ticker_per_cik, write_facts
from jobs.price_history import CHART_RANGE
from jobs.runtime import tracked_job
from store.canonical import DailyBar, SecTicker, StockSplit
from store.catalog import CatalogInstrument, load_universes
from store.engine import session_scope
from store.repos import (
    facts_asked_directly_since,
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
# Above this share of failed price requests the stored membership is left as it was.
MAX_FAILURE_SHARE = 0.05
# A rebuild that loses more than a fifth of the names needs the operator's word.
MIN_KEPT_SHARE = 0.8
# Common classes of one company trade close to each other; its warrants do not.
CLASS_GAP = Decimal("0.25")


@dataclass(frozen=True)
class Candidate:
    listing: SecTicker
    filer: Filer
    others: tuple[SecTicker, ...] = ()  # further tickers of the same company


@dataclass(frozen=True)
class Priced:
    listing: SecTicker
    bars: list[DailyBar]
    splits: list[StockSplit]


@dataclass(frozen=True)
class Stored:
    """What the database holds before the run."""

    members: dict[str, int]  # by CIK: the ticker of a company can change
    newer_than_bulk: frozenset[str] = frozenset()  # tickers SEC answered directly


class SmallCapBuild:
    """A member stays when a vendor gives no answer; it leaves only on a rule."""

    def __init__(
        self,
        archive: CompanyFactsArchive,
        yahoo: YahooClient,
        screen: SmallCapScreen,
        stored: Stored,
    ) -> None:
        self._archive = archive
        self._yahoo = yahoo
        self._screen = screen
        self._stored = stored
        self.report = ScreenReport()
        self.failures: list[str] = []
        self.kept: list[int] = []

    def candidates(self, classes: Sequence[Sequence[SecTicker]]) -> list[Candidate]:
        out: list[Candidate] = []
        unread = 0
        for tickers in classes:
            main = one_ticker_per_cik(tickers)[0]
            try:
                payload = self._archive.load(main.cik)
                filer = self._filer(payload) if payload else Filer(None)
            except (SecParseError, ValueError) as exc:
                self._no_answer(main, exc)
                unread += 1
                continue
            if self.report.passes(self._screen.filing_gap(filer)):
                others = tuple(item for item in tickers if item.ticker != main.ticker)
                out.append(Candidate(main, filer, others))
        self._check_failures("filings could not be read", unread, len(classes))
        return out

    def members(self, candidates: Sequence[Candidate]) -> list[int]:
        """Store every name that passes the price rules and return the ids."""
        ids: list[int] = []
        unanswered = 0
        for index, item in enumerate(candidates, start=1):
            try:
                chosen, gap = self._priced(item)
            except (YahooError, ValueError) as exc:
                if isinstance(exc, YahooHttpError) and exc.status_code == 429:
                    raise RuntimeError(f"Yahoo rate limited after {index - 1} names") from exc
                self._no_answer(item.listing, exc)
                unanswered += 1
                continue
            if self.report.passes(gap):
                ids.append(self._store(chosen))
            if index % 50 == 0:
                log.info("small caps %s/%s kept=%s", index, len(candidates), len(ids))
        self._check_failures("price requests failed", unanswered, len(candidates))
        return sorted({*ids, *self.kept})

    def _priced(self, item: Candidate) -> tuple[Priced, str | None]:
        """The main class, or another listed one when the main one hardly trades."""
        main = self._price(item.listing)
        gap = self._gap(item, main)
        if gap != "traded_value":
            return main, gap
        for listing in item.others:
            other = self._price(listing)
            # Warrants and preferred shares are listed under the same company.
            same = other.bars and abs(other.bars[-1].close / main.bars[-1].close - 1) <= CLASS_GAP
            if same and self._gap(item, other) is None:
                return other, None
        return main, gap

    def _price(self, listing: SecTicker) -> Priced:
        try:
            bars, splits = self._yahoo.fetch_history(
                yahoo_symbol(listing.ticker), range_=CHART_RANGE
            )
        except YahooParseError:
            return Priced(listing, [], [])  # Yahoo answered: it has no prices for the symbol
        return Priced(listing, bars, splits)

    def _gap(self, item: Candidate, priced: Priced) -> str | None:
        shares = self._shares(item, priced.splits)
        return self._screen.price_gap(shares, priced.bars, priced.splits)

    def _no_answer(self, listing: SecTicker, exc: Exception) -> None:
        self.failures.append(f"{listing.ticker}: {exc}")
        member = self._stored.members.get(listing.cik)
        if member is not None:
            self.kept.append(member)

    @staticmethod
    def _check_failures(what: str, failed: int, asked: int) -> None:
        if failed > MAX_FAILURE_SHARE * asked:
            raise RuntimeError(f"{failed} of {asked} {what}")

    def _filer(self, payload: dict) -> Filer:
        latest = ttm_from_facts(payload, require_quarters=True)
        if self._screen.size_gap(latest) is not None:
            return Filer(latest)
        assert latest is not None  # size_gap names the missing case
        return Filer(
            latest,
            tuple(QuarterHistory(payload).versions()),
            deposits_held(payload, latest.as_of),
            files_domestic_forms(payload, latest.as_of),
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

    def _store(self, item: Priced) -> int:
        listing = item.listing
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
            current = stored is None or (metric is not None and metric.as_of >= stored)
            if current and listing.ticker not in self._stored.newer_than_bulk:
                write_facts(session, instrument.id, payload, metric)
            upsert_daily_bars(session, instrument.id, item.bars)
            upsert_stock_splits(session, instrument.id, item.splits)
            return int(instrument.id)


def check_size(new: int, current: int, *, allow_shrink: bool) -> None:
    """An old bulk file or blank answers from Yahoo look like names that failed the rules."""
    if new == 0 or (not allow_shrink and new < MIN_KEPT_SHARE * current):
        raise RuntimeError(
            f"{new} small caps against {current} stored; membership left as it was"
            " (--allow-shrink accepts it, for example after a stricter threshold)"
        )


def build(
    *,
    zip_path: str | None = None,
    limit: int | None = None,
    dry_run: bool = False,
    allow_shrink: bool = False,
) -> dict:
    catalog = load_universes()
    config = catalog.small_cap
    if not settings.sec_user_agent.strip():
        raise RuntimeError("SEC_USER_AGENT is missing")
    with SecClient(settings.sec_user_agent) as sec:
        listed = sec.fetch_tickers(exchanges=config.exchanges)
        path = Path(zip_path) if zip_path else sec.ensure_facts_zip(max_age=ZIP_MAX_AGE)
    published = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    with session_scope() as session:
        larger = {item.cik for item in instruments_in_universe(session, "valuation")}
        stored = Stored(
            {item.cik: item.id for item in instruments_in_universe(session, UNIVERSE) if item.cik},
            facts_asked_directly_since(session, published - BULK_BUILD_MARGIN),
        )
    classes: dict[str, list[SecTicker]] = defaultdict(list)
    for item in listed:
        if item.cik not in larger:
            classes[item.cik].append(item)

    ids: list[int] = []
    with CompanyFactsArchive(path) as archive, YahooClient() as yahoo:
        run = SmallCapBuild(archive, yahoo, SmallCapScreen(config), stored)
        candidates = run.candidates(list(classes.values()))
        log.info("small caps: %s of %s pass the filing rules", len(candidates), len(classes))
        if not dry_run:
            ids = run.members(candidates[:limit])
    replaces = limit is None and not dry_run
    if replaces:
        check_size(len(ids), len(stored.members), allow_shrink=allow_shrink)
        with session_scope() as session:
            universe = upsert_universe(session, UNIVERSE, config.description)
            session.flush()
            replace_membership(session, universe.id, ids)
    return {
        "listed": len(classes),
        "candidates": len(candidates),
        "members": len(ids),
        "left": len(set(stored.members.values()) - set(ids)) if replaces else 0,
        "out": dict(run.report.out),
        "failures": run.failures,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", dest="zip_path", help="Path to an existing companyfacts.zip")
    parser.add_argument("--limit", type=int, help="Price only the first N; keep membership.")
    parser.add_argument("--dry-run", action="store_true", help="Filing rules only; no writes.")
    parser.add_argument(
        "--allow-shrink", action="store_true", help="Accept losing over a fifth of the members."
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    for name in ("httpx", "httpcore", "yfinance", "analytics.splits"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        with tracked_job(JOB_NAME) as run:
            result = build(
                zip_path=args.zip_path,
                limit=args.limit,
                dry_run=args.dry_run,
                allow_shrink=args.allow_shrink,
            )
            run.rows = result["members"]
            run.extra = {**result, "dry_run": args.dry_run, "limit": args.limit}
            log.info("build_small_caps %s", {**result, "failures": len(result["failures"])})
    except Exception:
        log.exception("build_small_caps failed")
        raise SystemExit(1) from None


if __name__ == "__main__":
    sys.exit(main())
