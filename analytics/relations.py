"""How one name's stored numbers relate: what drove the price, where the cash went,
what new capital earned, how much room the debt leaves, and how much was the market.

Pure arithmetic on stored rows. Every class returns None when an input is missing, so a
gap reads as unavailable instead of a partial answer.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from math import sqrt

TAX_RATE = 0.21  # US federal statutory, as in the reverse DCF (Northstar §9)
YEAR_DAYS = 365
MIN_SECTOR = 10
# A base near zero turns a ratio into noise; past these the read is unavailable.
MAX_EBITDA_SWING = 4.0  # EBITDA now / then, either way
MAX_ROIC = 2.0


@dataclass(frozen=True)
class Statement:
    """One TTM row in floats, share count already on the split basis of the closes."""

    as_of: date
    revenue: float | None = None
    ebitda: float | None = None
    ebit: float | None = None
    cfo: float | None = None
    capex: float | None = None
    fcf: float | None = None
    net_debt: float | None = None
    interest: float | None = None
    net_income: float | None = None
    equity: float | None = None
    shares: float | None = None


@dataclass(frozen=True)
class PriceAttribution:
    """Exact identity: price = EBITDA x (EV / EBITDA) x (market cap / EV) / shares.

    Each field is that factor's change over the window; (1 + a)(1 + b)... - 1 = price change.
    """

    start: date
    end: date
    price: float
    ebitda: float
    multiple: float
    equity_share: float  # market cap / EV: rises when debt falls
    per_share: float  # rises when the share count falls

    @classmethod
    def one_year(
        cls, closes: Sequence[tuple[date, float]], rows: Sequence[Statement]
    ) -> PriceAttribution | None:
        if not closes or not rows:
            return None
        end, price = closes[-1]
        target = end - timedelta(days=YEAR_DAYS)
        before = [item for item in closes if item[0] <= target]
        if not before:
            return None
        start, price_then = before[-1]
        now, then = _known(rows, end), _known(rows, start)
        if now is None or then is None or now.as_of == then.as_of:
            return None
        a, b = _factors(price, now), _factors(price_then, then)
        if a is None or b is None:
            return None
        if not 1 / MAX_EBITDA_SWING <= a[0] / b[0] <= MAX_EBITDA_SWING:
            return None
        return cls(
            start=start,
            end=end,
            price=price / price_then - 1,
            ebitda=a[0] / b[0] - 1,
            multiple=a[1] / b[1] - 1,
            equity_share=a[2] / b[2] - 1,
            per_share=b[3] / a[3] - 1,
        )


def _known(rows: Sequence[Statement], day: date) -> Statement | None:
    """Latest period ended by `day` (period-end convention of `analytics/valuation.py`)."""
    chosen = None
    for row in rows:
        if row.as_of <= day:
            chosen = row
    return chosen


def _factors(price: float, row: Statement) -> tuple[float, float, float, float] | None:
    if row.ebitda is None or row.net_debt is None or not row.shares or price <= 0:
        return None
    cap = price * row.shares
    ev = cap + row.net_debt
    if row.ebitda <= 0 or ev <= 0 or cap <= 0:
        return None
    return row.ebitda, ev / row.ebitda, cap / ev, row.shares


@dataclass(frozen=True)
class CapitalReturn:
    """After-tax EBIT on equity + net debt, and what the capital added over a year earned.

    Net debt nets cash only, so a large securities book counts as capital and lowers it.
    """

    roic: float
    roic_prior: float | None
    added_capital: float | None
    incremental: float | None  # only when capital grew by 5% or more

    @classmethod
    def of(cls, now: Statement, then: Statement | None) -> CapitalReturn | None:
        current = _nopat_capital(now)
        if current is None:
            return None
        nopat, capital = current
        prior = _nopat_capital(then) if then is not None else None
        if prior is None:
            return cls(nopat / capital, None, None, None)
        added = capital - prior[1]
        return cls(
            roic=nopat / capital,
            roic_prior=prior[0] / prior[1],
            added_capital=added,
            incremental=(nopat - prior[0]) / added if added >= 0.05 * prior[1] else None,
        )


def _nopat_capital(row: Statement) -> tuple[float, float] | None:
    if row.ebit is None or row.equity is None or row.net_debt is None:
        return None
    capital = row.equity + row.net_debt
    # Negative book equity (buybacks) or a cash pile makes the ratio meaningless.
    if row.equity <= 0 or capital <= 0:
        return None
    nopat = row.ebit * (1 - TAX_RATE)
    return (nopat, capital) if abs(nopat) <= MAX_ROIC * capital else None


@dataclass(frozen=True)
class DebtRoom:
    """How far EBITDA (EBIT) can fall before leverage (cover) reaches a level."""

    ebitda_fall: float | None
    ebit_fall: float | None

    @classmethod
    def of(cls, row: Statement, *, max_leverage: float, min_cover: float) -> DebtRoom:
        leverage = None
        if row.ebitda and row.ebitda > 0 and row.net_debt is not None and row.net_debt > 0:
            leverage = 1 - row.net_debt / (max_leverage * row.ebitda)
        cover = None
        if row.ebit and row.ebit > 0 and row.interest and row.interest > 0:
            cover = 1 - min_cover * row.interest / row.ebit
        return cls(leverage, cover)


@dataclass(frozen=True)
class BetaSplit:
    """Return over a window split into beta x market and the rest. Beta is the 1y estimate."""

    total: float
    market: float
    explained: float
    residual: float

    @classmethod
    def of(cls, total: float | None, market: float | None, beta: float | None) -> BetaSplit | None:
        """Both returns must cover the same dates."""
        if total is None or market is None or beta is None:
            return None
        return cls(total, market, beta * market, total - beta * market)


def one_month_move(annual_vol: float | None) -> float | None:
    """One standard deviation over 21 of 252 sessions."""
    return None if annual_vol is None else annual_vol * sqrt(21 / 252)


def percentile_in(sample: Sequence[float | None], value: float | None) -> float | None:
    """Share of `sample` at or below `value`, 0-100. None under MIN_SECTOR values."""
    known = [item for item in sample if item is not None]
    if value is None or len(known) < MIN_SECTOR:
        return None
    return 100 * sum(1 for item in known if item <= value) / len(known)


def change(now: float | None, then: float | None) -> float | None:
    """Relative change; None from a zero or negative base."""
    if now is None or then is None or then <= 0:
        return None
    return now / then - 1


def bounded(value: float | None, limit: float) -> float | None:
    """`value`, or None when its size says the denominator is near zero."""
    return value if value is not None and abs(value) <= limit else None


def ratio(num: float | None, den: float | None) -> float | None:
    return None if num is None or den is None or den <= 0 else num / den
