"""Universe E: curated foreign listings in their own currency. No network."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from api.ticker import Benchmarks, NameInputs, build_compare, build_ticker
from ingest.yahoo.errors import YahooHttpError
from ingest.yahoo.parse import open_session, quarterly_statements_from_frames
from ingest.yahoo.statements import discrete_quarters, reports_half_years
from jobs.ingest_foreign import ForeignListingSync, ForeignReport
from store.canonical import DailyBar, QuarterlyStatement
from store.catalog import CatalogInstrument, ForeignConfig, ForeignListing, load_universes
from store.engine import engine
from store.repos import (
    add_vendor_quarters,
    instrument_by_ticker,
    instruments_in_universe,
    quarters_known_on,
    upsert_instrument,
)
from store.tickers import tv_symbol

DAY = date(2026, 12, 30)
NOW = datetime(2026, 12, 30, 1, 0, tzinfo=UTC)
HALVES = ("2025-06-30", "2025-12-31", "2026-06-30")
LISTING = ForeignListing(ticker="TESTX.ST", name="Test AB", exchange="Stockholm", currency="SEK")
ENDS = ("2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30")


def _quarter(end: str, revenue: str = "100", **fields: Any) -> QuarterlyStatement:
    return QuarterlyStatement(
        symbol=LISTING.ticker,
        period_end=date.fromisoformat(end),
        currency=fields.pop("currency", "SEK"),
        revenue=Decimal(revenue),
        **fields,
    )


class FakeYahoo:
    def __init__(
        self,
        quarters: list[QuarterlyStatement] | None = None,
        *,
        currency: str | None = "SEK",
        error: Exception | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        self.quarters = [_quarter(end) for end in ENDS] if quarters is None else quarters
        self.error = error
        self.meta = meta or {"currency": currency}

    def fetch_history(self, symbol: str, *, range_: str) -> tuple[list[DailyBar], list[Any]]:
        if self.error is not None:
            raise self.error
        price = Decimal(300)
        bar = DailyBar(
            yahoo_symbol=symbol,
            date=date(2026, 12, 29),
            open=price,
            high=price,
            low=price,
            close=price,
            adj_close=price,
            volume=1,
        )
        return [bar], []

    def chart_meta(self, symbol: str) -> dict[str, Any]:
        return self.meta

    def fetch_quarterly_statements(self, symbol: str) -> list[QuarterlyStatement]:
        return self.quarters


# --- catalog and parsing -------------------------------------------------------------------


def test_the_list_has_yubico_in_kronor() -> None:
    listing = next(i for i in load_universes().foreign.listings if i.ticker == "YUBICO.ST")
    assert (listing.exchange, listing.currency) == ("Stockholm", "SEK")


@pytest.mark.parametrize("change", [{"ticker": "YUBICO"}, {"currency": "GBp"}, {"curency": "SEK"}])
def test_a_listing_needs_a_market_suffix_and_a_currency_code(change: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        ForeignListing.model_validate({**LISTING.model_dump(), **change})


def test_yubico_shape_operating_revenue_an_empty_column_and_no_capex() -> None:
    ends = pd.to_datetime(["2026-09-30", "2026-06-30", "2025-06-30"])
    nan = float("nan")
    income = pd.DataFrame(
        {
            "Operating Revenue": [708e6, 543.9e6, nan],
            "Gross Profit": [575.5e6, 435.4e6, nan],
            "Operating Income": [172e6, 77.7e6, nan],
        },
        index=ends,
    ).T
    cash = pd.DataFrame({"Operating Cash Flow": [226.5e6, 52e6, nan]}, index=ends).T
    quarters = quarterly_statements_from_frames("YUBICO.ST", "SEK", income, None, cash)
    assert [item.period_end for item in quarters] == [date(2026, 6, 30), date(2026, 9, 30)]
    assert quarters[-1].revenue == Decimal("708000000.0")
    assert quarters[-1].gross_profit == Decimal("575500000.0")
    assert quarters[-1].capex is None


def test_half_years_are_not_quarters() -> None:
    halves = [_quarter(end) for end in HALVES]
    assert discrete_quarters(halves) == [] and reports_half_years(halves)
    # The company switched to quarters in 2026: December closes a half-year.
    ends = ("2025-06-30", "2025-12-31", "2026-03-31", "2026-06-30")
    switched = [_quarter(end) for end in ends]
    assert [item.period_end.month for item in discrete_quarters(switched)] == [3, 6]
    assert not reports_half_years(switched)
    assert len(discrete_quarters([_quarter(end) for end in ENDS])) == 5


def _meta(start: str, end: str) -> dict[str, Any]:
    regular = {"start": pd.Timestamp(start), "end": pd.Timestamp(end)}
    return {
        "currency": "SEK",
        "exchangeTimezoneName": "Europe/Stockholm",
        "currentTradingPeriod": {"regular": regular},
    }


def test_a_price_is_a_close_only_after_the_session() -> None:
    meta = _meta("2026-12-29T09:00+01:00", "2026-12-29T17:30+01:00")
    assert open_session(meta, datetime(2026, 12, 29, 13, 0, tzinfo=UTC)) == date(2026, 12, 29)
    assert open_session(meta, datetime(2026, 12, 29, 16, 40, tzinfo=UTC)) == date(2026, 12, 29)
    assert open_session(meta, datetime(2026, 12, 29, 17, 0, tzinfo=UTC)) is None
    assert open_session({}, datetime(2026, 12, 29, 13, 0, tzinfo=UTC)) is None


def test_tradingview_symbol_of_a_stockholm_listing() -> None:
    assert tv_symbol("YUBICO.ST") == "OMXSTO:YUBICO"
    assert tv_symbol("VOLV-B.ST") == "OMXSTO:VOLV_B"
    assert tv_symbol("BRK-B") == "BRK-B"
    assert tv_symbol("ST") == "ST"  # Sensata, not the Stockholm suffix


# --- ticker page ---------------------------------------------------------------------------


def _row(end: str, revenue: int, ebit: int | None = 10) -> SimpleNamespace:
    return SimpleNamespace(
        period_end=date.fromisoformat(end),
        revenue=Decimal(revenue),
        gross_profit=Decimal(revenue) / 2,
        ebit=None if ebit is None else Decimal(ebit),
        cfo=None,
        source="yahoo",
    )


def test_the_page_shows_kronor_and_no_comparison_with_spy() -> None:
    series = [(date.fromordinal(DAY.toordinal() - 300 + i), 100.0 + i % 7) for i in range(300)]
    inputs = {
        "universes": ["foreign"],
        "closes": series,
        "adj_closes": series,
        "quarters": [_row("2025-09-30", 100), _row("2026-06-30", 90), _row("2026-09-30", 125)],
    }
    bench = Benchmarks(adj={"SPY": series, "QQQ": series})

    def page(currency: str | None):
        instrument = SimpleNamespace(ticker="TESTX.ST", name="Test AB", currency=currency)
        return build_ticker(NameInputs(instrument=instrument, **inputs), bench, today=DAY)

    foreign = page("SEK")
    assert foreign.identity.currency == "SEK"
    assert foreign.quarters[-1].revenue_growth_1y == pytest.approx(0.25)
    assert foreign.quarters[1].revenue_growth_1y is None
    assert foreign.quarters[-1].ebit_margin == pytest.approx(0.08)
    assert foreign.technicals.rel_spy_3m is None
    assert foreign.risk.beta_spy is None
    assert foreign.risk.vol_1y is not None
    assert page(None).risk.beta_spy == pytest.approx(1.0)


def test_compare_does_not_correlate_across_currencies() -> None:
    series = [(date.fromordinal(DAY.toordinal() - 60 + i), 100.0 + i % 7) for i in range(60)]
    items = [
        NameInputs(
            instrument=SimpleNamespace(ticker=ticker, name=ticker, currency=currency),
            closes=series,
            adj_closes=series,
        )
        for ticker, currency in (("A.ST", "SEK"), ("B.ST", "SEK"), ("C", None))
    ]
    page = build_compare(items, Benchmarks(), requested=[], missing=[], today=DAY)
    matrix = page.corr.matrix
    assert matrix[0][1] == pytest.approx(1.0) and matrix[2][2] == pytest.approx(1.0)
    assert matrix[0][2] is None and matrix[2][1] is None


# --- storage (Postgres, rolled back) -------------------------------------------------------


def _postgres_up() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT currency FROM instrument LIMIT 1"))
        return True
    except Exception:
        return False


needs_db = pytest.mark.skipif(not _postgres_up(), reason="postgres not available")


@pytest.fixture
def session() -> Iterator[Session]:
    with engine.connect() as conn:
        outer = conn.begin()
        db = Session(bind=conn, join_transaction_mode="create_savepoint")
        try:
            yield db
        finally:
            db.close()
            outer.rollback()


def _run(db: Session, yahoo: FakeYahoo, *listings: ForeignListing) -> ForeignReport:
    @contextmanager
    def scope() -> Iterator[Session]:
        yield db
        db.flush()

    config = ForeignConfig(listings=list(listings))
    return ForeignListingSync(config, yahoo, now=NOW, session_factory=scope).run()  # type: ignore[arg-type]


def _members(db: Session) -> list[str]:
    return [item.ticker for item in instruments_in_universe(db, "foreign")]


@needs_db
def test_a_listing_is_stored_with_its_currency_and_quarters(session: Session) -> None:
    report = _run(session, FakeYahoo(), LISTING)
    assert (report.bars, report.quarters) == (1, 5)
    assert _members(session) == [LISTING.ticker]
    instrument = instrument_by_ticker(session, LISTING.ticker)
    assert instrument.currency == "SEK"
    rows = quarters_known_on(session, instrument.id, DAY)
    assert [row.source for row in rows] == ["yahoo"] * 5
    assert quarters_known_on(session, instrument.id, date(2026, 12, 29)) == []
    # A later upsert without a currency (another job) must not turn kronor into dollars.
    item = CatalogInstrument(ticker=LISTING.ticker, yahoo=LISTING.ticker, name="Test AB")
    assert upsert_instrument(session, item).currency == "SEK"


@needs_db
def test_a_price_of_an_open_session_is_not_stored(session: Session) -> None:
    trading = _meta("2026-12-29T09:00+01:00", "2026-12-31T17:30+01:00")
    assert _run(session, FakeYahoo(meta=trading), LISTING).bars == 0


@needs_db
def test_quarters_accumulate_and_only_changes_are_written(session: Session) -> None:
    _run(session, FakeYahoo(), LISTING)
    found = instrument_by_ticker(session, LISTING.ticker).id
    later = date(2027, 2, 12)
    sent = [
        _quarter("2026-06-30"),
        _quarter("2026-09-30", "110", cfo=Decimal(5)),
        _quarter("2026-12-31", "120.004"),
    ]
    assert add_vendor_quarters(session, found, sent, seen_on=later) == 2
    assert add_vendor_quarters(session, found, sent, seen_on=later) == 0
    assert add_vendor_quarters(session, found, [_quarter("2026-09-30", "110")], seen_on=later) == 0
    session.expire_all()
    assert [int(row.revenue) for row in quarters_known_on(session, found, DAY)] == [100] * 5
    now = quarters_known_on(session, found, later)
    assert [int(row.revenue) for row in now] == [100, 100, 100, 100, 110, 120]
    assert now[-2].cfo == 5


@needs_db
@pytest.mark.parametrize(
    "yahoo",
    [
        FakeYahoo(currency="GBp"),
        FakeYahoo([_quarter(end, currency="EUR") for end in ENDS]),
        FakeYahoo([_quarter(end) for end in HALVES]),
    ],
)
def test_a_name_that_breaks_a_rule_is_skipped(session: Session, yahoo: FakeYahoo) -> None:
    report = _run(session, yahoo, LISTING)
    assert len(report.skipped) == 1 and not report.stored and not report.failures
    assert instrument_by_ticker(session, LISTING.ticker) is None
    assert _members(session) == []


@needs_db
def test_silence_keeps_a_member_and_the_list_removes_it(session: Session) -> None:
    _run(session, FakeYahoo(), LISTING)
    silent = _run(session, FakeYahoo(error=YahooHttpError("timeout")), LISTING)
    assert silent.failures and _members(session) == [LISTING.ticker]
    for sent in ([], [_quarter("2026-09-30")], [_quarter("2026-03-31"), _quarter("2026-09-30")]):
        thin = _run(session, FakeYahoo(sent), LISTING)
        assert thin.failures and _members(session) == [LISTING.ticker]
    _run(session, FakeYahoo())
    assert _members(session) == []
    assert instrument_by_ticker(session, LISTING.ticker) is not None


@needs_db
def test_a_new_currency_never_joins_the_old_history(session: Session) -> None:
    _run(session, FakeYahoo(), LISTING)
    euros = FakeYahoo([_quarter(end, currency="EUR") for end in ENDS], currency="EUR")
    report = _run(session, euros, LISTING.model_copy(update={"currency": "EUR"}))
    assert report.skipped == ["TESTX.ST: history is stored in SEK"]
    assert instrument_by_ticker(session, LISTING.ticker).currency == "SEK"
