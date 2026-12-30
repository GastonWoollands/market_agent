from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from ingest.yahoo.errors import YahooParseError
from store.canonical import (
    DailyBar,
    EpsRevision,
    IntradayBar,
    OptionQuote,
    OptionUnderlying,
    QuarterlyStatement,
    QuoteSnapshot,
    StockSplit,
)

ET = ZoneInfo("America/New_York")
# Yahoo prices run up to 15 minutes late; the closing auction comes on top.
QUOTE_DELAY = timedelta(minutes=20)


def _dec(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        if value != value:  # NaN
            return None
    except Exception:
        return None
    return Decimal(str(value))


def _session_date(index_value: Any) -> date:
    ts = getattr(index_value, "to_pydatetime", lambda: index_value)()
    if isinstance(ts, datetime):
        return ts.date()
    return date.fromisoformat(str(index_value)[:10])


def open_session(meta: dict[str, Any], now: datetime) -> date | None:
    """The exchange's current day while its last price is not the close yet, else None."""
    regular = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    zone = meta.get("exchangeTimezoneName")
    if not zone or regular.get("start") is None or regular.get("end") is None:
        return None
    if now >= _as_of(regular["end"]) + QUOTE_DELAY:
        return None
    return _as_of(regular["start"]).astimezone(ZoneInfo(zone)).date()


def _as_of(value: Any) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    to_pydatetime = getattr(value, "to_pydatetime", None)
    if callable(to_pydatetime):
        converted = to_pydatetime()
        if isinstance(converted, datetime):
            if converted.tzinfo is None:
                return converted.replace(tzinfo=UTC)
            return converted.astimezone(UTC)
    timestamp = getattr(value, "timestamp", None)
    if callable(timestamp):
        return datetime.fromtimestamp(float(timestamp()), tz=UTC)
    return datetime.fromtimestamp(int(value), tz=UTC)


def _row_get(row: Any, *names: str) -> Any:
    for name in names:
        if name in row.index:
            value = row[name]
            if value is not None:
                return value
    return None


def bars_from_history(frame: Any, symbol: str) -> list[DailyBar]:
    if frame is None or getattr(frame, "empty", True):
        raise YahooParseError(f"{symbol}: history is empty")

    bars: list[DailyBar] = []
    seen: set[date] = set()
    for index_value, row in frame.iterrows():
        close = _dec(_row_get(row, "Close", "close"))
        if close is None:
            continue
        session_date = _session_date(index_value)
        if session_date in seen:
            continue
        seen.add(session_date)
        adj = _dec(_row_get(row, "Adj Close", "AdjClose", "adjclose")) or close
        volume_raw = _row_get(row, "Volume", "volume")
        volume = int(volume_raw) if volume_raw is not None and volume_raw == volume_raw else 0
        bars.append(
            DailyBar(
                yahoo_symbol=symbol,
                date=session_date,
                open=_dec(_row_get(row, "Open", "open")) or close,
                high=_dec(_row_get(row, "High", "high")) or close,
                low=_dec(_row_get(row, "Low", "low")) or close,
                close=close,
                adj_close=adj,
                volume=volume,
            )
        )
    if not bars:
        raise YahooParseError(f"{symbol}: no usable daily bars")
    return bars


def splits_from_history(frame: Any, symbol: str) -> list[StockSplit]:
    """Split events from a `history(actions=True)` frame. No column or no events → []."""
    if frame is None or getattr(frame, "empty", True):
        return []
    if "Stock Splits" not in getattr(frame, "columns", ()):
        return []
    splits: dict[date, StockSplit] = {}
    for index_value, row in frame.iterrows():
        ratio = _dec(row["Stock Splits"])
        if ratio is None or ratio <= 0 or ratio == 1:
            continue
        day = _session_date(index_value)
        splits[day] = StockSplit(yahoo_symbol=symbol, date=day, ratio=ratio)
    return [splits[day] for day in sorted(splits)]


def bars_from_intraday(frame: Any, symbol: str, interval: str) -> list[IntradayBar]:
    if frame is None or getattr(frame, "empty", True):
        raise YahooParseError(f"{symbol}: intraday is empty")

    bars: list[IntradayBar] = []
    seen: set[datetime] = set()
    for index_value, row in frame.iterrows():
        close = _dec(_row_get(row, "Close", "close"))
        if close is None:
            continue
        ts = _as_of(index_value)
        if ts in seen:
            continue
        seen.add(ts)
        volume_raw = _row_get(row, "Volume", "volume")
        volume = int(volume_raw) if volume_raw is not None and volume_raw == volume_raw else 0
        bars.append(
            IntradayBar(
                yahoo_symbol=symbol,
                ts=ts,
                interval=interval,
                open=_dec(_row_get(row, "Open", "open")) or close,
                high=_dec(_row_get(row, "High", "high")) or close,
                low=_dec(_row_get(row, "Low", "low")) or close,
                close=close,
                volume=volume,
            )
        )
    if not bars:
        raise YahooParseError(f"{symbol}: no usable intraday bars")
    return bars


def listing_from_chart_meta(symbol: str, meta: dict[str, Any] | None) -> tuple[str, str | None]:
    payload = meta or {}
    name = str(payload.get("shortName") or payload.get("longName") or symbol).strip()
    exchange = payload.get("exchangeName")
    exchange_s = str(exchange).strip() if exchange else None
    return name or symbol, exchange_s or None


def snapshot_from_chart_meta(symbol: str, meta: dict[str, Any] | None) -> QuoteSnapshot | None:
    payload = meta or {}
    price = _dec(payload.get("regularMarketPrice"))
    if price is None:
        return None
    prev = (
        _dec(payload.get("previousClose"))
        or _dec(payload.get("regularMarketPreviousClose"))
        or _dec(payload.get("chartPreviousClose"))
    )
    change_pct = None
    if prev is not None and prev != 0:
        change_pct = (price / prev - 1) * Decimal("100")
    as_of = _as_of(payload.get("regularMarketTime"))
    volume_raw = payload.get("regularMarketVolume")
    return QuoteSnapshot(
        yahoo_symbol=symbol,
        price=price,
        change_pct=change_pct,
        volume=int(volume_raw) if volume_raw is not None else None,
        market_state=payload.get("marketState"),
        as_of=as_of,
    )


def option_quotes_from_frame(frame: Any, symbol: str, expiry: date, kind: str) -> list[OptionQuote]:
    """One side of `option_chain(expiry)`. Rows without a strike are dropped."""
    if frame is None or getattr(frame, "empty", True):
        return []
    quotes: list[OptionQuote] = []
    for row in frame.to_dict("records"):
        strike = _dec(row.get("strike"))
        if strike is None or strike <= 0:
            continue
        last_trade = row.get("lastTradeDate")
        quotes.append(
            OptionQuote(
                symbol=symbol,
                expiry=expiry,
                kind=kind,
                strike=strike,
                bid=_dec(row.get("bid")),
                ask=_dec(row.get("ask")),
                last=_dec(row.get("lastPrice")),
                volume=_int(row.get("volume")),
                open_interest=_int(row.get("openInterest")),
                vendor_iv=_dec(row.get("impliedVolatility")),
                last_trade_at=_optional_as_of(last_trade),
            )
        )
    return quotes


def underlying_from_quote(symbol: str, quote: dict[str, Any] | None) -> OptionUnderlying:
    """Spot, quote time, dividend yield and the next earnings date from the chain's quote."""
    quote = quote or {}
    spot = _dec(quote.get("regularMarketPrice"))
    stamp = quote.get("regularMarketTime")
    if spot is None or spot <= 0 or not isinstance(stamp, int | float):
        raise YahooParseError(f"{symbol}: option chain has no underlying price")
    quote_at = datetime.fromtimestamp(stamp, tz=UTC)
    as_of = quote_at.astimezone(ET).date()
    dividend = _dec(quote.get("dividendYield"))  # percent on this endpoint
    earnings: date | None = None
    for key in ("earningsTimestamp", "earningsTimestampStart"):
        value = quote.get(key)
        if isinstance(value, int | float):
            day = datetime.fromtimestamp(value, tz=UTC).astimezone(ET).date()
            if day >= as_of:
                earnings = day
                break
    estimate = quote.get("isEarningsDateEstimate")
    return OptionUnderlying(
        symbol=symbol,
        as_of=as_of,
        spot=spot,
        quote_at=quote_at,
        dividend_yield=None if dividend is None else dividend / 100,
        earnings_date=earnings,
        earnings_estimate=estimate if isinstance(estimate, bool) and earnings else None,
    )


def _int(value: Any) -> int | None:
    number = _dec(value)
    return None if number is None else int(number)


def _optional_as_of(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        return _as_of(value)
    except Exception:
        return None


# yfinance column names (the revision frame mixes `Days` / `days`).
_TREND = {
    "current": "eps_current",
    "7daysAgo": "eps_7d",
    "30daysAgo": "eps_30d",
    "60daysAgo": "eps_60d",
    "90daysAgo": "eps_90d",
}
_REVISIONS = {
    "upLast7days": "up_7d",
    "upLast30days": "up_30d",
    "downLast7Days": "down_7d",
    "downLast30days": "down_30d",
}


def eps_revisions_from_frames(symbol: str, trend: Any, revisions: Any) -> list[EpsRevision]:
    """Yahoo earningsTrend frames (indexed by period: 0q, +1q, 0y, +1y) -> one row per period.

    Empty for names Yahoo has no estimates for (ETFs, thin coverage).
    """
    periods: dict[str, dict[str, Any]] = {}
    for frame, columns, convert in ((trend, _TREND, _dec), (revisions, _REVISIONS, _int)):
        if frame is None or getattr(frame, "empty", True):
            continue
        for period, row in frame.iterrows():
            fields = periods.setdefault(str(period), {})
            for column, field in columns.items():
                if column in row.index:
                    fields[field] = convert(row[column])
    return [
        EpsRevision(symbol=symbol, period=period, **fields)
        for period, fields in periods.items()
        if any(value is not None for value in fields.values())
    ]


# Yahoo statement row labels (yfinance 1.x), in priority order per field. Missing rows read
# as None: banks have no operating income line, and labels vary by filer.
_INCOME_ROWS: dict[str, tuple[str, ...]] = {
    "revenue": ("Total Revenue", "Operating Revenue"),
    "gross_profit": ("Gross Profit",),
    "operating_income": ("Operating Income", "Total Operating Income As Reported"),
    "depreciation": (
        "Reconciled Depreciation",
        "Depreciation And Amortization In Income Statement",
    ),
    "net_income": ("Net Income Common Stockholders", "Net Income"),
    "interest_expense": ("Interest Expense", "Interest Expense Non Operating"),
}
_BALANCE_ROWS: dict[str, tuple[str, ...]] = {
    "cash": ("Cash And Cash Equivalents",),
    "equity": ("Stockholders Equity", "Common Stock Equity"),
    "total_liabilities": ("Total Liabilities Net Minority Interest",),
    "current_liabilities": ("Current Liabilities",),
    "deferred_revenue_current": ("Current Deferred Revenue",),
    "ordinary_shares": ("Ordinary Shares Number", "Share Issued"),
}
_CASHFLOW_ROWS: dict[str, tuple[str, ...]] = {
    "cfo": ("Operating Cash Flow", "Cash Flow From Continuing Operating Activities"),
    "capex": ("Capital Expenditure",),
}


def quarterly_statements_from_frames(
    symbol: str, currency: str | None, income: Any, balance: Any, cashflow: Any
) -> list[QuarterlyStatement]:
    """Yahoo quarterly frames (rows = line items, columns = period ends) -> one row per quarter.

    Only quarters with revenue are kept. Newest last.
    """
    if not currency:
        raise YahooParseError(f"{symbol}: no financialCurrency on Yahoo")
    by_end: dict[date, dict[str, Any]] = {}
    frames = ((income, _INCOME_ROWS), (balance, _BALANCE_ROWS), (cashflow, _CASHFLOW_ROWS))
    for frame, rows in frames:
        if frame is None or getattr(frame, "empty", True):
            continue
        for column in frame.columns:
            end = _period_end(column)
            fields = by_end.setdefault(end, {})
            for field, labels in rows.items():
                fields[field] = _first_row(frame, labels, column)
    if balance is not None and not getattr(balance, "empty", True):
        for column in balance.columns:
            fields = by_end.setdefault(_period_end(column), {})
            fields["debt"] = _debt_ex_leases(balance, column)
    out: list[QuarterlyStatement] = []
    for end, fields in sorted(by_end.items()):
        if fields.get("revenue") is None:
            continue
        capex = fields.get("capex")
        out.append(
            QuarterlyStatement(
                symbol=symbol,
                period_end=end,
                currency=currency.upper(),
                **{**fields, "capex": None if capex is None else abs(capex)},
            )
        )
    return out


def _period_end(column: Any) -> date:
    if isinstance(column, datetime):
        return column.date()
    if isinstance(column, date):
        return column
    to_pydatetime = getattr(column, "to_pydatetime", None)
    if callable(to_pydatetime):
        return to_pydatetime().date()
    return date.fromisoformat(str(column)[:10])


def _first_row(frame: Any, labels: tuple[str, ...], column: Any) -> Decimal | None:
    for label in labels:
        if label in frame.index:
            value = _dec(frame.at[label, column])
            if value is not None:
                return value
    return None


def _debt_ex_leases(balance: Any, column: Any) -> Decimal | None:
    """Total debt minus lease liabilities; borrowings parts when no total is reported."""
    total = _first_row(balance, ("Total Debt",), column)
    leases = _first_row(balance, ("Capital Lease Obligations",), column)
    if total is not None:
        return total - (leases or Decimal(0))
    parts = [
        _first_row(balance, ("Long Term Debt",), column),
        _first_row(balance, ("Current Debt",), column),
    ]
    found = [item for item in parts if item is not None]
    return sum(found, Decimal(0)) if found else None
