from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from store.base import Base


class Instrument(Base):
    __tablename__ = "instrument"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    yahoo_symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    exchange: Mapped[str | None] = mapped_column(String(32))
    asset_class: Mapped[str] = mapped_column(String(16), nullable=False)
    sector: Mapped[str | None] = mapped_column(String(64))
    industry: Mapped[str | None] = mapped_column(String(128))
    cik: Mapped[str | None] = mapped_column(String(10), index=True)
    figi: Mapped[str | None] = mapped_column(String(12))
    # Prices and statements of a curated foreign listing. NULL = US listing in dollars.
    currency: Mapped[str | None] = mapped_column(String(3))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    memberships: Mapped[list["UniverseMember"]] = relationship(back_populates="instrument")


class Universe(Base):
    __tablename__ = "universe"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)

    members: Mapped[list["UniverseMember"]] = relationship(
        back_populates="universe", cascade="all, delete-orphan"
    )


class UniverseMember(Base):
    __tablename__ = "universe_member"

    universe_id: Mapped[int] = mapped_column(
        ForeignKey("universe.id", ondelete="CASCADE"), primary_key=True
    )
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )

    universe: Mapped[Universe] = relationship(back_populates="members")
    instrument: Mapped[Instrument] = relationship(back_populates="memberships")


class JobRun(Base):
    __tablename__ = "job_run"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    rows_written: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    extra: Mapped[dict[str, Any] | None] = mapped_column("meta", JSONB)

    __table_args__ = (CheckConstraint("status IN ('running', 'ok', 'error')", name="status"),)


class BarDaily(Base):
    __tablename__ = "bar_daily"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    open: Mapped[Decimal] = mapped_column("o", Numeric(18, 6), nullable=False)
    high: Mapped[Decimal] = mapped_column("h", Numeric(18, 6), nullable=False)
    low: Mapped[Decimal] = mapped_column("l", Numeric(18, 6), nullable=False)
    close: Mapped[Decimal] = mapped_column("c", Numeric(18, 6), nullable=False)
    adj_close: Mapped[Decimal] = mapped_column("adj_c", Numeric(18, 6), nullable=False)
    volume: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    source: Mapped[str] = mapped_column(String(16), nullable=False)

    instrument: Mapped[Instrument] = relationship()


class StockSplitRow(Base):
    """Yahoo split events. Yahoo closes are split-adjusted; SEC share counts are as reported."""

    __tablename__ = "stock_split"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    ratio: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)


class QuoteLatest(Base):
    __tablename__ = "quote_latest"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    price: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    change_pct: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    volume: Mapped[int | None] = mapped_column(BigInteger)
    market_state: Mapped[str | None] = mapped_column(String(16))
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    instrument: Mapped[Instrument] = relationship()


class BarIntraday(Base):
    __tablename__ = "bar_intraday"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    interval: Mapped[str] = mapped_column(String(8), primary_key=True)
    open: Mapped[Decimal] = mapped_column("o", Numeric(18, 6), nullable=False)
    high: Mapped[Decimal] = mapped_column("h", Numeric(18, 6), nullable=False)
    low: Mapped[Decimal] = mapped_column("l", Numeric(18, 6), nullable=False)
    close: Mapped[Decimal] = mapped_column("c", Numeric(18, 6), nullable=False)
    volume: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    instrument: Mapped[Instrument] = relationship()


class MacroSeries(Base):
    __tablename__ = "macro_series"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    unit: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    fred_id: Mapped[str | None] = mapped_column(String(32))

    observations: Mapped[list["MacroObservation"]] = relationship(
        back_populates="series", cascade="all, delete-orphan"
    )


class MacroObservation(Base):
    __tablename__ = "macro_observation"

    series_id: Mapped[str] = mapped_column(
        ForeignKey("macro_series.id", ondelete="CASCADE"), primary_key=True
    )
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    value: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)

    series: Mapped[MacroSeries] = relationship(back_populates="observations")


class OddsSnapshot(Base):
    """Latest prediction-market read per (source, slot): Polymarket and Kalshi."""

    __tablename__ = "odds_snapshot"
    __table_args__ = (UniqueConstraint("source", "slug", name="uq_odds_snapshot_source_slug"),)

    source: Mapped[str] = mapped_column(String(16), primary_key=True, default="polymarket")
    slot: Mapped[str] = mapped_column(String(64), primary_key=True)
    slug: Mapped[str] = mapped_column(String(128), nullable=False)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    implied_yes: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    liquidity: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    raw: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class ReturnStats(Base):
    __tablename__ = "return_stats"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    ret_1w: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    ret_1m: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    ret_3m: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    ret_1y: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    indexed: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)

    instrument: Mapped[Instrument] = relationship()


class CreditImplied(Base):
    """Equity-implied credit bucket per name (`analytics/credit.py`, Northstar §9)."""

    __tablename__ = "credit_implied"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    statement_as_of: Mapped[date] = mapped_column(Date, nullable=False)
    market_cap: Mapped[Decimal] = mapped_column(Numeric(20, 2), nullable=False)
    default_point: Mapped[Decimal] = mapped_column(Numeric(20, 2), nullable=False)
    vol_equity: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    asset_value: Mapped[Decimal] = mapped_column(Numeric(20, 2), nullable=False)
    vol_asset: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    risk_free: Mapped[Decimal] = mapped_column(Numeric(10, 6), nullable=False)
    dd: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    bucket: Mapped[str] = mapped_column(String(4), nullable=False)
    position: Mapped[str] = mapped_column(String(8), nullable=False)
    bucket_oas_bp: Mapped[Decimal | None] = mapped_column(Numeric(10, 1))
    calibration_version: Mapped[str] = mapped_column(String(32), nullable=False)


class CreditAnchor(Base):
    """Median distance to default per rating bucket over the fitted calibration set."""

    __tablename__ = "credit_anchor"

    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    bucket: Mapped[str] = mapped_column(String(4), primary_key=True)
    median_dd: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    names: Mapped[int] = mapped_column(Integer, nullable=False)
    oas_bp: Mapped[Decimal | None] = mapped_column(Numeric(10, 1))
    calibration_version: Mapped[str] = mapped_column(String(32), nullable=False)


class OptionChainSnapshot(Base):
    """Yahoo chain rows for the options scope, strikes within the stored moneyness band.

    `iv` is ours (Black-Scholes on the bid/ask mid, out-of-the-money side only);
    `vendor_iv` is Yahoo's, kept for reference.
    """

    __tablename__ = "option_chain_snapshot"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    expiry: Mapped[date] = mapped_column(Date, primary_key=True)
    kind: Mapped[str] = mapped_column(String(1), primary_key=True)
    strike: Mapped[Decimal] = mapped_column(Numeric(14, 4), primary_key=True)
    bid: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    ask: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    last: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    volume: Mapped[int | None] = mapped_column(Integer)
    open_interest: Mapped[int | None] = mapped_column(Integer)
    vendor_iv: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    iv: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    last_trade_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (CheckConstraint("kind IN ('C', 'P')", name="ck_option_chain_snapshot_kind"),)


class OptionStats(Base):
    """Daily options read per name (`analytics/options.py`, Northstar §9)."""

    __tablename__ = "option_stats"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    spot: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    quote_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    risk_free: Mapped[Decimal] = mapped_column(Numeric(10, 6), nullable=False)
    atm_iv_30d: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    atm_iv_90d: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    term_slope: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    skew_30d: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    rv_1y: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    iv_rv: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    call_volume: Mapped[int] = mapped_column(BigInteger, nullable=False)
    put_volume: Mapped[int] = mapped_column(BigInteger, nullable=False)
    call_oi: Mapped[int] = mapped_column(BigInteger, nullable=False)
    put_oi: Mapped[int] = mapped_column(BigInteger, nullable=False)
    pc_volume: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    pc_oi: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    earnings_date: Mapped[date | None] = mapped_column(Date)
    earnings_estimate: Mapped[bool | None] = mapped_column(Boolean)
    move_expiry: Mapped[date | None] = mapped_column(Date)
    expected_move: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    expiries: Mapped[int] = mapped_column(Integer, nullable=False)
    contracts: Mapped[int] = mapped_column(Integer, nullable=False)


class OptionsMarketStats(Base):
    """Cboe daily market statistics per product (Cboe exchange volume, not all US venues)."""

    __tablename__ = "options_market_stats"

    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    product: Mapped[str] = mapped_column(String(16), primary_key=True)
    pc_ratio: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    call_volume: Mapped[int] = mapped_column(BigInteger, nullable=False)
    put_volume: Mapped[int] = mapped_column(BigInteger, nullable=False)
    call_oi: Mapped[int] = mapped_column(BigInteger, nullable=False)
    put_oi: Mapped[int] = mapped_column(BigInteger, nullable=False)


class CotPosition(Base):
    """CFTC Traders in Financial Futures, one weekly report per contract (futures only)."""

    __tablename__ = "cot_position"

    contract_code: Mapped[str] = mapped_column(String(16), primary_key=True)
    report_date: Mapped[date] = mapped_column(Date, primary_key=True)
    market: Mapped[str] = mapped_column(Text, nullable=False)
    open_interest: Mapped[int] = mapped_column(BigInteger, nullable=False)
    dealer_long: Mapped[int] = mapped_column(BigInteger, nullable=False)
    dealer_short: Mapped[int] = mapped_column(BigInteger, nullable=False)
    asset_mgr_long: Mapped[int] = mapped_column(BigInteger, nullable=False)
    asset_mgr_short: Mapped[int] = mapped_column(BigInteger, nullable=False)
    lev_money_long: Mapped[int] = mapped_column(BigInteger, nullable=False)
    lev_money_short: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ShortInterest(Base):
    """FINRA consolidated short interest, twice monthly per settlement date."""

    __tablename__ = "short_interest"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    settlement_date: Mapped[date] = mapped_column(Date, primary_key=True)
    short_shares: Mapped[int] = mapped_column(BigInteger, nullable=False)
    prev_short_shares: Mapped[int | None] = mapped_column(BigInteger)
    avg_daily_volume: Mapped[int | None] = mapped_column(BigInteger)
    days_to_cover: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    change_pct: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))


class EpsRevisionRow(Base):
    """Yahoo earningsTrend per period (0q, +1q, 0y, +1y): street EPS now and back, revisions."""

    __tablename__ = "eps_revision"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    period: Mapped[str] = mapped_column(String(8), primary_key=True)
    eps_current: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    eps_7d: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    eps_30d: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    eps_60d: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    eps_90d: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    up_7d: Mapped[int | None] = mapped_column(Integer)
    up_30d: Mapped[int | None] = mapped_column(Integer)
    down_7d: Mapped[int | None] = mapped_column(Integer)
    down_30d: Mapped[int | None] = mapped_column(Integer)


class RiskStats(Base):
    """Per-name price risk from adjusted closes (`analytics/risk.py`)."""

    __tablename__ = "risk_stats"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    sessions: Mapped[int] = mapped_column(Integer, nullable=False)
    vol_3m: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    vol_1y: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    downside_vol_1y: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    beta_spy: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    beta_qqq: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    corr_spy: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    max_drawdown_1y: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    drawdown: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))

    instrument: Mapped[Instrument] = relationship()


class RrgPoint(Base):
    __tablename__ = "rrg_point"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    rs_ratio: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    rs_momentum: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    quadrant: Mapped[str] = mapped_column(String(16), nullable=False)

    instrument: Mapped[Instrument] = relationship()

    __table_args__ = (
        CheckConstraint(
            "quadrant IN ('leading', 'weakening', 'lagging', 'improving')",
            name="ck_rrg_point_quadrant",
        ),
    )


class NewsItem(Base):
    __tablename__ = "news_item"

    guid: Mapped[str] = mapped_column(String(512), primary_key=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    publisher: Mapped[str] = mapped_column(String(255), nullable=False)
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    # Vendor summary (Finnhub); NULL for Google News RSS, which ships title + link only.
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)


class EventItem(Base):
    __tablename__ = "event_item"

    slug: Mapped[str] = mapped_column(String(128), primary_key=True)
    date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    ticker: Mapped[str | None] = mapped_column(String(32))
    extra: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    __table_args__ = (
        CheckConstraint(
            "kind IN ('fomc', 'cpi', 'pce', 'nfp', 'gdp', 'jolts', 'earnings', "
            "'election', 'central_bank', 'speech', 'minutes', 'beige_book', "
            "'ism', 'treasury', 'other')",
            name="ck_event_item_kind",
        ),
    )


class PolicyItem(Base):
    __tablename__ = "policy_item"

    guid: Mapped[str] = mapped_column(String(512), primary_key=True)
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    speaker: Mapped[str | None] = mapped_column(String(128))
    excerpt: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(16), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "kind IN ('speech', 'statement', 'minutes', 'testimony')",
            name="ck_policy_item_kind",
        ),
    )


class EvidencePack(Base):
    __tablename__ = "evidence_pack"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    as_of: Mapped[date] = mapped_column(Date, unique=True, nullable=False)
    pack: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OutlookReport(Base):
    __tablename__ = "outlook_report"

    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    body_md: Mapped[str] = mapped_column(Text, nullable=False)
    body_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    pack_id: Mapped[int | None] = mapped_column(ForeignKey("evidence_pack.id"))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("status IN ('ok', 'fallback')", name="ck_outlook_report_status"),
    )


class MetricTtm(Base):
    __tablename__ = "metric_ttm"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    revenue: Mapped[Decimal] = mapped_column(Numeric(20, 2), nullable=False)
    ebitda: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    fcf: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    cfo: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    capex: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    ebit: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    interest_expense: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    net_debt: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    shares: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    current_liabilities: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    total_liabilities: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    deferred_revenue_current: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    # TTM profit attributable to the parent and latest parent equity (P/E, P/B, ROE).
    net_income: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    equity: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    # `sec` (companyfacts) or `yahoo` (vendor quarters, curated foreign filers only).
    source: Mapped[str] = mapped_column(String(16), nullable=False)

    instrument: Mapped[Instrument] = relationship()


class MetricQuarter(Base):
    """Discrete quarters, append-style: a restatement is a new row with its own `filed_at`.

    As known on day D = the newest `filed_at` ≤ D; as first filed = the oldest.
    `yahoo` rows (foreign listings) are in `instrument.currency`, and their `filed_at` is the
    day the job first saw the value: no filing date, so never an input of a validation.
    """

    __tablename__ = "metric_quarter"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    period_end: Mapped[date] = mapped_column(Date, primary_key=True)
    filed_at: Mapped[date] = mapped_column(Date, primary_key=True)
    revenue: Mapped[Decimal] = mapped_column(Numeric(20, 2), nullable=False)
    gross_profit: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    ebit: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    cfo: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    capex: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    source: Mapped[str] = mapped_column(String(16), nullable=False)

    instrument: Mapped[Instrument] = relationship()


class StrategySignal(Base):
    """Names a strategy lists on a day, with every rule and its number.

    Live rows only: the names found by a validation run are never written here, because the
    forward record is the one without survivorship bias.
    """

    __tablename__ = "strategy_signal"

    strategy: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    # One version = one set of rules; the job refuses to mix two under the same number.
    rules_hash: Mapped[str] = mapped_column(String(16), nullable=False)
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)

    instrument: Mapped[Instrument] = relationship()


class StrategyValidation(Base):
    """One report per strategy version and sample. The holdout is written once."""

    __tablename__ = "strategy_validation"

    strategy: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    sample: Mapped[str] = mapped_column(String(16), primary_key=True)
    rules: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    report: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    read_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "sample IN ('development', 'holdout')", name="ck_strategy_validation_sample"
        ),
    )


class MetricFy(Base):
    """Fiscal-year snapshot (revenue YoY, accrual, gems inputs). Curated columns only."""

    __tablename__ = "metric_fy"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    fiscal_year: Mapped[int] = mapped_column(Integer, nullable=False)
    revenue: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    net_income: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    cfo: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    gross_profit: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    ebit: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    total_assets: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    current_assets: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    current_liabilities: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    long_term_debt: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    total_liabilities: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    retained_earnings: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    equity: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    shares: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    source: Mapped[str] = mapped_column(String(16), nullable=False)

    instrument: Mapped[Instrument] = relationship()


class ValuationDaily(Base):
    __tablename__ = "valuation_daily"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    ev: Mapped[Decimal] = mapped_column(Numeric(20, 2), nullable=False)
    ebitda: Mapped[Decimal] = mapped_column(Numeric(20, 2), nullable=False)
    ev_ebitda: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    pctile_5y: Mapped[Decimal | None] = mapped_column(Numeric(8, 4))
    ebitda_growth_1y: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    multiple_change_1y: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    comparable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sample_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    instrument: Mapped[Instrument] = relationship()


class OpportunityScore(Base):
    __tablename__ = "opportunity_score"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    rank: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    total: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    cheap: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    quality: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    change: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    setup: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    insider: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    risk: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    trap: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    fcf_margin: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    ret_3m: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    ret_12_1: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))

    instrument: Mapped[Instrument] = relationship()


class ScoreExclusion(Base):
    """Valuation members kept out of `opportunity_score` by a data-quality rule.

    `reasons` = [{"rule": "fcf_one_off", "values": {...}}, ...] (`analytics.scores.ScoreGate`).
    """

    __tablename__ = "score_exclusion"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    reasons: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)

    instrument: Mapped[Instrument] = relationship()


class QuantScore(Base):
    """Ratio snapshot + gem flag. f_score / z_score / f_tests / z_components: legacy, NULL."""

    __tablename__ = "quant_score"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    fy_as_of: Mapped[date | None] = mapped_column(Date)
    f_score: Mapped[int | None] = mapped_column(Integer)
    z_score: Mapped[Decimal | None] = mapped_column(Numeric(8, 4))
    z_inapplicable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    market_cap: Mapped[Decimal | None] = mapped_column(Numeric(20, 2))
    revenue_growth_yoy: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    fcf_yield: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    debt_to_equity: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    is_gem_candidate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    f_tests: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    z_components: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    instrument: Mapped[Instrument] = relationship()

    __table_args__ = (
        CheckConstraint(
            "f_score IS NULL OR (f_score >= 0 AND f_score <= 9)",
            name="ck_quant_score_f_score",
        ),
    )


class RegimeSnapshot(Base):
    """Macro regime classification snapshot."""

    __tablename__ = "regime_snapshot"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    as_of: Mapped[date] = mapped_column(Date, nullable=False, unique=True, index=True)
    growth_regime: Mapped[str] = mapped_column(String(20), nullable=False)
    inflation_regime: Mapped[str] = mapped_column(String(20), nullable=False)
    policy_regime: Mapped[str] = mapped_column(String(20), nullable=False)
    volatility_regime: Mapped[str] = mapped_column(String(20), nullable=False)
    growth_confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    inflation_confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    policy_confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    volatility_confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    metrics: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class OpportunityMemoRow(Base):
    __tablename__ = "opportunity_memo"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), primary_key=True
    )
    as_of: Mapped[date] = mapped_column(Date, primary_key=True)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    why_scored: Mapped[str] = mapped_column(Text, nullable=False)
    what_10q_changed: Mapped[str] = mapped_column(Text, nullable=False)
    invalidation: Mapped[str] = mapped_column(Text, nullable=False)
    caveats: Mapped[str] = mapped_column(Text, nullable=False)
    pack: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)

    instrument: Mapped[Instrument] = relationship()

    __table_args__ = (
        CheckConstraint("status IN ('ok', 'fallback')", name="ck_opportunity_memo_status"),
    )
