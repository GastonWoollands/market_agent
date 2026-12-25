"""Risk flags on the Ticker page: rules with levels in `config/risk_flags.yaml`.

A flag is `fired`, `clear` or `unknown`. A missing input is never `clear`: the page lists
what could not be checked. Flags are not summed, weighted or ranked (Northstar §9).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal, Protocol

from analytics.credit import BUCKETS
from analytics.phrasing import pct, signed_pct, times, usd
from analytics.relations import Statement

State = Literal["fired", "clear", "unknown"]
Severity = Literal["amber", "red"]


class _Levels(Protocol):
    amber: float
    red: float


@dataclass(frozen=True)
class RiskFlag:
    rule: str
    label: str
    state: State
    severity: Severity | None
    detail: str
    as_of: date | None = None


@dataclass(frozen=True)
class FlagInputs:
    """Numbers the page already shows. `bank` drops the rules that do not apply to one."""

    statement: Statement | None
    # Latest earlier quarter that does carry net debt, when the newest one does not.
    last_leverage: tuple[float, date] | None = None
    ttm_cfo: float | None = None
    ttm_income: float | None = None
    interest_cover: float | None = None
    share_change: float | None = None
    financing_gap: float | None = None
    fiscal_cfo: float | None = None
    fiscal_income: float | None = None
    fiscal_as_of: date | None = None
    implied_bucket: str | None = None
    implied_as_of: date | None = None
    implied_missing: str | None = None
    short_share: float | None = None
    short_as_of: date | None = None
    earnings: date | None = None
    earnings_sessions: int | None = None
    price_as_of: date | None = None
    today: date | None = None
    member: bool = False
    exclusions: tuple[str, ...] = field(default=())
    bank: bool = False


class RiskFlags:
    def __init__(self, rules: Any, *, ttm_stale_days: int, price_stale_days: int) -> None:
        self._rules = rules
        self._ttm_days = ttm_stale_days
        self._price_days = price_stale_days

    def evaluate(self, x: FlagInputs) -> list[RiskFlag]:
        company = (
            []
            if x.bank
            else [
                self._leverage(x),
                self._cover(x),
                self._cash_burn(x),
                self._accrual(x),
                self._credit(x),
            ]
        )
        return [
            *company,
            self._dilution(x),
            self._short(x),
            self._earnings(x),
            self._ttm_age(x),
            self._price_age(x),
            self._exclusion(x),
        ]

    def _leverage(self, x: FlagInputs) -> RiskFlag:
        rule, label = "leverage", "Leverage"
        row = x.statement
        if row is None or row.net_debt is None:
            why = "net debt not stored for the latest quarter"
            if x.last_leverage is not None:
                value, day = x.last_leverage
                why += f"; it was {times(value)} EBITDA on {day}"
            return _unknown(rule, label, why, row)
        if row.net_debt <= 0:
            return RiskFlag(rule, label, "clear", None, f"Net cash {usd(-row.net_debt)}", row.as_of)
        if row.ebitda is None:
            return _unknown(rule, label, "EBITDA not stored", row)
        if row.ebitda <= 0:
            text = f"Net debt {usd(row.net_debt)} with TTM EBITDA {usd(row.ebitda)}"
            return RiskFlag(rule, label, "fired", "red", text, row.as_of)
        value = row.net_debt / row.ebitda
        return _high(
            rule,
            label,
            value,
            self._rules.leverage,
            f"Net debt / EBITDA {times(value)}",
            times,
            row.as_of,
        )

    def _cover(self, x: FlagInputs) -> RiskFlag:
        rule, label = "interest_cover", "Interest cover"
        row = x.statement
        if x.interest_cover is None:
            if row is not None and row.net_debt is not None and row.net_debt <= 0:
                detail = "Net cash; interest expense not stored"
                return RiskFlag(rule, label, "clear", None, detail, row.as_of)
            return _unknown(rule, label, "EBIT or interest expense not stored", row)
        levels = self._rules.interest_cover
        severity = _severity(-x.interest_cover, -levels.amber, -levels.red)
        text = f"EBIT covers interest {times(x.interest_cover)}"
        if severity:
            text += f" (rule: below {times(levels.red if severity == 'red' else levels.amber)})"
        return RiskFlag(rule, label, "fired" if severity else "clear", severity, text, _as_of(row))

    def _cash_burn(self, x: FlagInputs) -> RiskFlag:
        rule, label = "cash_burn", "Cash burn"
        row = x.statement
        if row is None or row.fcf is None:
            return _unknown(rule, label, "FCF not stored", row)
        if row.fcf >= 0:
            return RiskFlag(rule, label, "clear", None, f"TTM FCF {usd(row.fcf)}", row.as_of)
        text = f"TTM FCF {usd(row.fcf)}"
        if x.financing_gap is not None:
            text += f", {pct(x.financing_gap)} of market cap to be financed"
        red = (
            x.financing_gap is not None
            and x.financing_gap >= self._rules.cash_burn.red_financing_gap
        )
        return RiskFlag(rule, label, "fired", "red" if red else "amber", text, row.as_of)

    def _accrual(self, x: FlagInputs) -> RiskFlag:
        rule, label = "accrual", "Earnings not in cash"
        if x.fiscal_cfo is None or x.fiscal_income is None:
            return _unknown(rule, label, "fiscal-year CFO or net income not stored")
        fired = x.fiscal_cfo <= x.fiscal_income
        text = f"Fiscal-year CFO {usd(x.fiscal_cfo)} vs net income {usd(x.fiscal_income)}"
        if x.ttm_cfo is not None and x.ttm_income is not None:
            text += f"; latest TTM {usd(x.ttm_cfo)} vs {usd(x.ttm_income)}"
        return RiskFlag(
            rule,
            label,
            "fired" if fired else "clear",
            "amber" if fired else None,
            text,
            x.fiscal_as_of,
        )

    def _credit(self, x: FlagInputs) -> RiskFlag:
        rule, label = "implied_credit", "Implied credit"
        if x.implied_bucket is None:
            return _unknown(rule, label, x.implied_missing or "implied bucket not computed")
        levels = self._rules.implied_credit
        place = BUCKETS.index(x.implied_bucket)
        severity = _severity(place, BUCKETS.index(levels.amber), BUCKETS.index(levels.red))
        text = f"Equity-implied bucket {x.implied_bucket}"
        return RiskFlag(
            rule, label, "fired" if severity else "clear", severity, text, x.implied_as_of
        )

    def _dilution(self, x: FlagInputs) -> RiskFlag:
        rule, label = "dilution", "Dilution"
        if x.share_change is None:
            return _unknown(rule, label, "no share count a year apart", x.statement)
        return _high(
            rule,
            label,
            x.share_change,
            self._rules.dilution,
            f"Shares {signed_pct(x.share_change)} over 1y",
            pct,
            _as_of(x.statement),
        )

    def _short(self, x: FlagInputs) -> RiskFlag:
        rule, label = "short_interest", "Short interest"
        if x.short_share is None:
            return _unknown(rule, label, "no short interest stored")
        return _high(
            rule,
            label,
            x.short_share,
            self._rules.short_interest,
            f"{pct(x.short_share)} of shares outstanding sold short",
            pct,
            x.short_as_of,
        )

    def _earnings(self, x: FlagInputs) -> RiskFlag:
        rule, label = "earnings_near", "Earnings near"
        if x.earnings is None or x.earnings_sessions is None:
            return _unknown(rule, label, "no upcoming earnings date stored")
        fired = x.earnings_sessions <= self._rules.earnings_near.sessions
        text = f"Reports {x.earnings} ({x.earnings_sessions} sessions)"
        return RiskFlag(
            rule, label, "fired" if fired else "clear", "amber" if fired else None, text
        )

    def _ttm_age(self, x: FlagInputs) -> RiskFlag:
        rule, label = "stale_ttm", "Old financials"
        if x.statement is None or x.today is None:
            return _unknown(rule, label, "no TTM stored")
        age = (x.today - x.statement.as_of).days
        fired = age > self._ttm_days
        text = f"Latest TTM is {age} days old"
        if fired:
            text += f" (rule: over {self._ttm_days})"
        return RiskFlag(
            rule,
            label,
            "fired" if fired else "clear",
            "amber" if fired else None,
            text,
            x.statement.as_of,
        )

    def _price_age(self, x: FlagInputs) -> RiskFlag:
        rule, label = "stale_price", "Old price"
        if x.price_as_of is None or x.today is None:
            return RiskFlag(rule, label, "fired", "red", "No stored daily bars")
        age = (x.today - x.price_as_of).days
        fired = age > self._price_days
        text = f"Last close is {age} days old: every price-based number here is from then"
        return RiskFlag(
            rule,
            label,
            "fired" if fired else "clear",
            "red" if fired else None,
            text if fired else f"Last close is {age} days old",
            x.price_as_of,
        )

    def _exclusion(self, x: FlagInputs) -> RiskFlag:
        rule, label = "score_exclusion", "Data rule"
        if not x.member:
            return _unknown(rule, label, "outside the valuation universe, data rules not run")
        if not x.exclusions:
            return RiskFlag(rule, label, "clear", None, "No active data-quality exclusion")
        text = "Kept out of the Ideas ranking: " + ", ".join(x.exclusions)
        return RiskFlag(rule, label, "fired", "amber", text)


def _high(rule, label, value, levels: _Levels, text, fmt, as_of) -> RiskFlag:
    severity = _severity(value, levels.amber, levels.red)
    if severity:
        level = levels.red if severity == "red" else levels.amber
        text += f" (rule: {fmt(level)} or more)"
    return RiskFlag(rule, label, "fired" if severity else "clear", severity, text, as_of)


def _severity(value: float, amber: float, red: float) -> Severity | None:
    if value >= red:
        return "red"
    return "amber" if value >= amber else None


def _unknown(rule: str, label: str, why: str, row: Statement | None = None) -> RiskFlag:
    return RiskFlag(rule, label, "unknown", None, why, _as_of(row))


def _as_of(row: Statement | None) -> date | None:
    return None if row is None else row.as_of
