from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict


class DailyBar(BaseModel):
    model_config = ConfigDict(frozen=True)

    yahoo_symbol: str
    date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    adj_close: Decimal
    volume: int = 0


class StockSplit(BaseModel):
    """A split from the Yahoo history. `ratio` = new shares per old (5 = 5:1, 0.2 = 1:5)."""

    model_config = ConfigDict(frozen=True)

    yahoo_symbol: str
    date: date
    ratio: Decimal


class IntradayBar(BaseModel):
    """5m (and similar) bars. Do not reuse DailyBar — that type collapses to a session date."""

    model_config = ConfigDict(frozen=True)

    yahoo_symbol: str
    ts: datetime
    interval: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int = 0


class QuoteSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    yahoo_symbol: str
    price: Decimal
    change_pct: Decimal | None = None
    volume: int | None = None
    market_state: str | None = None
    as_of: datetime


class MacroPoint(BaseModel):
    model_config = ConfigDict(frozen=True)

    series_id: str
    date: date
    value: Decimal


class CboeProductStat(BaseModel):
    """One Cboe product's day: put/call ratio, volume and open interest (Cboe exchange only)."""

    model_config = ConfigDict(frozen=True)

    as_of: date
    product: str
    pc_ratio: Decimal | None = None
    call_volume: int
    put_volume: int
    call_oi: int
    put_oi: int


class CotReport(BaseModel):
    """One CFTC TFF futures-only report row: contracts long / short per trader class."""

    model_config = ConfigDict(frozen=True)

    contract_code: str
    report_date: date
    market: str
    open_interest: int
    dealer_long: int
    dealer_short: int
    asset_mgr_long: int
    asset_mgr_short: int
    lev_money_long: int
    lev_money_short: int


class ShortInterestReport(BaseModel):
    """FINRA consolidated short interest for one symbol at one settlement date."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    settlement_date: date
    short_shares: int
    prev_short_shares: int | None = None
    avg_daily_volume: int | None = None
    days_to_cover: Decimal | None = None
    change_pct: Decimal | None = None


class EpsRevision(BaseModel):
    """Yahoo earningsTrend for one period: consensus EPS now and back, analysts revising."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    period: str
    eps_current: Decimal | None = None
    eps_7d: Decimal | None = None
    eps_30d: Decimal | None = None
    eps_60d: Decimal | None = None
    eps_90d: Decimal | None = None
    up_7d: int | None = None
    up_30d: int | None = None
    down_7d: int | None = None
    down_30d: int | None = None


class KalshiMarket(BaseModel):
    """One Kalshi contract inside an event. Prices are dollars per $1 payout."""

    model_config = ConfigDict(frozen=True)

    ticker: str
    label: str
    strike_type: str | None = None
    floor_strike: Decimal | None = None
    cap_strike: Decimal | None = None
    yes_bid: Decimal | None = None
    yes_ask: Decimal | None = None
    last_price: Decimal | None = None
    volume: Decimal = Decimal(0)
    open_interest: Decimal = Decimal(0)


class KalshiEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    ticker: str
    series: str
    title: str
    sub_title: str = ""
    strike_date: datetime | None = None
    markets: tuple[KalshiMarket, ...] = ()


class OptionQuote(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str
    expiry: date
    kind: Literal["C", "P"]
    strike: Decimal
    bid: Decimal | None = None
    ask: Decimal | None = None
    last: Decimal | None = None
    volume: int | None = None
    open_interest: int | None = None
    vendor_iv: Decimal | None = None
    last_trade_at: datetime | None = None


class OptionUnderlying(BaseModel):
    """Underlying quote that ships with the chain: spot, its time, dividend yield, earnings."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    as_of: date
    spot: Decimal
    quote_at: datetime
    dividend_yield: Decimal | None = None
    earnings_date: date | None = None
    earnings_estimate: bool | None = None


class OddsPoint(BaseModel):
    model_config = ConfigDict(frozen=True)

    slug: str
    question: str
    implied_yes: Decimal
    liquidity: Decimal | None = None
    as_of: datetime
    raw: dict | None = None
    slot: str = ""
    source: str = "polymarket"


class NewsHeadline(BaseModel):
    model_config = ConfigDict(frozen=True)

    guid: str
    title: str
    url: str
    publisher: str
    published_at: datetime
    category: str
    query: str
    summary: str | None = None


class CalendarEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    slug: str
    date: date
    title: str
    kind: str
    source: str
    ticker: str | None = None
    extra: dict | None = None


class PolicyDoc(BaseModel):
    model_config = ConfigDict(frozen=True)

    guid: str
    published_at: datetime
    title: str
    url: str
    kind: str
    speaker: str | None = None
    excerpt: str | None = None
    source: str = "fed_rss"


class SecTicker(BaseModel):
    model_config = ConfigDict(frozen=True)

    cik: str
    ticker: str
    name: str
    exchange: str


class SecProfile(BaseModel):
    """Issuer classification from the SEC submissions endpoint."""

    model_config = ConfigDict(frozen=True)

    cik: str
    sic: int | None = None
    sic_description: str | None = None


class MetricTtm(BaseModel):
    model_config = ConfigDict(frozen=True)

    cik: str
    as_of: date
    revenue: Decimal
    ebitda: Decimal | None = None
    fcf: Decimal | None = None
    cfo: Decimal | None = None
    capex: Decimal | None = None
    ebit: Decimal | None = None
    interest_expense: Decimal | None = None
    net_debt: Decimal | None = None
    shares: Decimal | None = None
    # Balance-sheet instants on `as_of`, for the credit default point.
    current_liabilities: Decimal | None = None
    total_liabilities: Decimal | None = None
    deferred_revenue_current: Decimal | None = None
    net_income: Decimal | None = None
    equity: Decimal | None = None


class MetricQuarter(BaseModel):
    """One discrete quarter as known on `filed_at`. A restatement is a new version."""

    model_config = ConfigDict(frozen=True)

    cik: str
    period_end: date
    filed_at: date
    revenue: Decimal
    gross_profit: Decimal | None = None
    ebit: Decimal | None = None
    cfo: Decimal | None = None
    capex: Decimal | None = None


class QuarterlyStatement(BaseModel):
    """One quarter of Yahoo income / balance / cash-flow lines (vendor data, Phase 1.15).

    Flows are for the three months ending `period_end`; balance lines are instants on it.
    `capex` is positive. `debt` excludes lease liabilities, like the SEC parser.
    """

    model_config = ConfigDict(frozen=True)

    symbol: str
    period_end: date
    currency: str
    revenue: Decimal | None = None
    gross_profit: Decimal | None = None
    operating_income: Decimal | None = None
    depreciation: Decimal | None = None
    net_income: Decimal | None = None
    interest_expense: Decimal | None = None
    cfo: Decimal | None = None
    capex: Decimal | None = None
    debt: Decimal | None = None
    cash: Decimal | None = None
    equity: Decimal | None = None
    total_liabilities: Decimal | None = None
    current_liabilities: Decimal | None = None
    deferred_revenue_current: Decimal | None = None
    ordinary_shares: Decimal | None = None


class MetricFy(BaseModel):
    """One fiscal-year snapshot from companyfacts. Not a fact warehouse."""

    model_config = ConfigDict(frozen=True)

    cik: str
    as_of: date
    fiscal_year: int
    revenue: Decimal | None = None
    net_income: Decimal | None = None
    cfo: Decimal | None = None
    gross_profit: Decimal | None = None
    ebit: Decimal | None = None
    total_assets: Decimal | None = None
    current_assets: Decimal | None = None
    current_liabilities: Decimal | None = None
    long_term_debt: Decimal | None = None
    total_liabilities: Decimal | None = None
    retained_earnings: Decimal | None = None
    equity: Decimal | None = None
    shares: Decimal | None = None
