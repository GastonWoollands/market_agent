"""Cross-reads: two stored numbers of one name that pull in different directions.

Each read states both numbers and the question they leave open. It is a fixed rule with
sizes in `config/risk_flags.yaml`, not a verdict: nothing is scored, and a read whose
inputs are missing is simply absent (the rows already say what is unavailable).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from analytics.credit import BUCKETS
from analytics.phrasing import ordinal, pct, signed_pct, times, usd
from analytics.relations import MAX_EBITDA_SWING, Statement, change, ratio


@dataclass(frozen=True)
class CrossRead:
    key: str
    title: str
    detail: str
    question: str


@dataclass(frozen=True)
class CrossInputs:
    now: Statement | None = None
    then: Statement | None = None
    ebitda_growth: float | None = None
    own_pctile: float | None = None
    ev_ebitda: float | None = None
    sector_multiple_pctile: float | None = None
    sector_growth_pctile: float | None = None
    ret_3m: float | None = None
    eps_change_90d: float | None = None
    share_change: float | None = None
    implied_bucket: str | None = None
    implied_position: str | None = None
    agency_bucket: str | None = None
    agency_rating: str | None = None
    agency_as_of: str | None = None


class CrossReads:
    def __init__(self, rules: Any) -> None:
        self._r = rules

    def evaluate(self, x: CrossInputs) -> list[CrossRead]:
        swing = _ebitda_swing(x)
        if swing is not None:
            # Every multiple and growth figure below rests on that EBITDA.
            x = replace(
                x,
                ebitda_growth=None,
                own_pctile=None,
                sector_multiple_pctile=None,
                sector_growth_pctile=None,
                share_change=None,  # its read compares debt with that EBITDA
            )
        rules: tuple[Callable[[CrossInputs], CrossRead | None], ...] = (
            self._growth_vs_cash,
            self._income_vs_cash,
            self._own_history_vs_growth,
            self._sector_price_vs_growth,
            self._own_vs_sector,
            self._price_vs_estimates,
            self._buyback_vs_debt,
            self._market_vs_agency,
        )
        reads = [read for rule in rules if (read := rule(x)) is not None]
        if any(read.key == "growth_vs_cash" for read in reads) and _capex_only(x.now):
            # Same story twice: capex is the whole gap between net income and FCF.
            reads = [read for read in reads if read.key != "income_vs_cash"]
        return [swing, *reads] if swing is not None else reads

    def _growth_vs_cash(self, x: CrossInputs) -> CrossRead | None:
        if x.now is None or x.then is None or x.ebitda_growth is None:
            return None
        fcf = change(x.now.fcf, x.then.fcf)
        if fcf is None or x.ebitda_growth < self._r.growth_min or fcf > self._r.fcf_drop:
            return None
        text = f"EBITDA {signed_pct(x.ebitda_growth)} but FCF {signed_pct(fcf)} over 1y."
        now, then = ratio(x.now.capex, x.now.cfo), ratio(x.then.capex, x.then.cfo)
        capex_led = now is not None and then is not None and now > then
        if now is not None and then is not None:
            text += f" Capex took {pct(now, 0)} of CFO, from {pct(then, 0)}."
        question = (
            "Is the extra capex growth that will earn its cost, or the new price of staying in?"
            if capex_led
            else "Capex does not explain it: working capital, taxes or interest?"
        )
        return CrossRead("growth_vs_cash", "Profit up, free cash down", text, question)

    def _income_vs_cash(self, x: CrossInputs) -> CrossRead | None:
        row = x.now
        if row is None or row.net_income is None or row.net_income <= 0:
            return None
        if row.fcf is None or row.fcf / row.net_income >= self._r.cash_conversion_min:
            return None
        text = f"Net income {usd(row.net_income)}, FCF {usd(row.fcf)}"
        if row.cfo is not None:
            text += f", CFO {usd(row.cfo)}"
        operating = row.cfo is not None and row.cfo < row.net_income
        question = (
            "CFO is below net income too: receivables, inventory, or gains that are not cash?"
            if operating
            else "CFO covers net income, so the gap is capex: how much of it is maintenance?"
            if row.cfo is not None
            else "Is the gap capex or earnings quality?"
        )
        return CrossRead("income_vs_cash", "Earnings ahead of cash", text + " (TTM).", question)

    def _own_history_vs_growth(self, x: CrossInputs) -> CrossRead | None:
        if x.own_pctile is None or x.ebitda_growth is None:
            return None
        base = f"EV/EBITDA is at the {ordinal(x.own_pctile)} percentile of its own 5y"
        growth = f"EBITDA {signed_pct(x.ebitda_growth)} over 1y"
        if x.own_pctile <= self._r.own_cheap_pctile and x.ebitda_growth < 0:
            return CrossRead(
                "cheap_and_shrinking",
                "Low multiple on falling earnings",
                f"{base} while {growth}.",
                "Is EBITDA near a trough, or is the multiple low because it keeps falling?",
            )
        if x.own_pctile <= self._r.own_cheap_pctile and x.ebitda_growth >= self._r.growth_min:
            return CrossRead(
                "cheap_and_growing",
                "Low multiple on growing earnings",
                f"{base} while {growth}.",
                "What does the market expect to stop: growth, margin or cash conversion?",
            )
        if x.own_pctile >= self._r.own_rich_pctile and x.ebitda_growth < self._r.growth_min:
            return CrossRead(
                "rich_and_slow",
                "High multiple without growth",
                f"{base} while {growth}.",
                "What future improvement is the multiple already paying for?",
            )
        return None

    def _sector_price_vs_growth(self, x: CrossInputs) -> CrossRead | None:
        paid, got = x.sector_multiple_pctile, x.sector_growth_pctile
        if paid is None or got is None or abs(paid - got) < self._r.sector_gap_points:
            return None
        text = (
            f"In its sector the multiple is at the {ordinal(paid)} percentile "
            f"and EBITDA growth at the {ordinal(got)}."
        )
        if paid > got:
            question = "Do margin, return on capital or stability justify the premium?"
            return CrossRead("premium_vs_growth", "Paying more than the growth", text, question)
        question = "Is the growth cyclical or one-off, or is it a risk the sector lacks?"
        return CrossRead("discount_vs_growth", "Paying less than the growth", text, question)

    def _own_vs_sector(self, x: CrossInputs) -> CrossRead | None:
        own, sector = x.own_pctile, x.sector_multiple_pctile
        if own is None or sector is None or x.ev_ebitda is None:
            return None
        low, high = self._r.own_cheap_pctile, self._r.own_rich_pctile
        if not ((own <= low and sector >= high) or (own >= high and sector <= low)):
            return None
        return CrossRead(
            "own_vs_sector",
            "History and sector disagree",
            f"{times(x.ev_ebitda)} EV/EBITDA is the {ordinal(own)} percentile of its own 5y "
            f"and the {ordinal(sector)} of its sector today.",
            "Which yardstick still applies: did the business change, or the sector's mix?",
        )

    def _price_vs_estimates(self, x: CrossInputs) -> CrossRead | None:
        price, eps = x.ret_3m, x.eps_change_90d
        if price is None or eps is None:
            return None
        if abs(price) < self._r.price_move_3m or abs(eps) < self._r.revision_90d:
            return None
        if (price > 0) == (eps > 0):
            return None
        up = eps > 0
        return CrossRead(
            "price_vs_estimates",
            "Price and estimates diverge",
            f"Price {signed_pct(price)} over 3m; next-year consensus EPS "
            f"{signed_pct(eps)} over 90d.",
            "Is the price ahead of cuts analysts have not made, or is it the multiple only?"
            if up
            else "What is the price seeing that the estimates are not?",
        )

    def _buyback_vs_debt(self, x: CrossInputs) -> CrossRead | None:
        if x.now is None or x.then is None or x.share_change is None:
            return None
        now, then = (ratio(row.net_debt, row.ebitda) for row in (x.now, x.then))
        if now is None or then is None or x.share_change > self._r.buyback_min:
            return None
        if now - then < self._r.leverage_rise:
            return None
        return CrossRead(
            "buyback_vs_debt",
            "Fewer shares, more debt",
            f"Shares {signed_pct(x.share_change)} while net debt / EBITDA went "
            f"{times(then)} to {times(now)} over 1y.",
            "How much of EPS growth is borrowed, and can it continue at this leverage?",
        )

    def _market_vs_agency(self, x: CrossInputs) -> CrossRead | None:
        if x.implied_bucket is None or x.agency_bucket is None:
            return None
        gap = BUCKETS.index(x.implied_bucket) - BUCKETS.index(x.agency_bucket)
        # "above" sits between two anchors: one notch of rounding, not a disagreement.
        if gap < self._r.rating_gap_buckets or (gap == 1 and x.implied_position == "above"):
            return None
        dated = f" as of {x.agency_as_of}" if x.agency_as_of else ""
        return CrossRead(
            "market_vs_agency",
            "Equity market below the rating agency",
            f"Equity-implied bucket {x.implied_bucket}; agency "
            f"{x.agency_rating or x.agency_bucket}{dated}.",
            "Is it equity volatility alone, or a balance sheet the agency has yet to re-rate?",
        )


def _capex_only(row: Statement | None) -> bool:
    return (
        row is not None
        and row.cfo is not None
        and row.net_income is not None
        and row.cfo >= row.net_income
    )


def _ebitda_swing(x: CrossInputs) -> CrossRead | None:
    if x.now is None or x.then is None:
        return None
    now, then = x.now.ebitda, x.then.ebitda
    if now is None or then is None or then <= 0:
        return None
    if 1 / MAX_EBITDA_SWING <= now / then <= MAX_EBITDA_SWING:
        return None
    return CrossRead(
        "ebitda_swing",
        "EBITDA jumped off its base",
        f"TTM EBITDA {usd(then)} to {usd(now)} in a year.",
        "An impairment or one-off, or a real break? Until that is settled its multiple and growth "
        "say little.",
    )
