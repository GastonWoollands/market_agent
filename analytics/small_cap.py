"""Who belongs to universe D (Northstar §7). No vendor calls, no DB.

Losing money is not a reason to stay out: a turnaround starts there. A name needs filed
quarters, a share count, a size inside the band and enough trading to buy and sell it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from statistics import median

from analytics.splits import ShareBasis
from ingest.sec.parse import fresh_ttm
from store.canonical import DailyBar, MetricQuarter, MetricTtm, StockSplit
from store.catalog import SmallCapConfig

# About three months: one busy week does not make a name liquid.
TRADED_SESSIONS = 63
# A name without a close this recent has stopped trading.
MAX_BAR_AGE = timedelta(days=10)
# Longest wait for a filer on time: third quarter to 10-K is about 165 days.
MAX_FILING_AGE_DAYS = 200


@dataclass(frozen=True)
class Filer:
    """What the filings say, before asking for a price."""

    latest: MetricTtm | None
    quarters: tuple[MetricQuarter, ...] = ()
    deposits: Decimal | None = None


class SmallCapScreen:
    """Each check returns the rule that keeps a name out, or None when it passes."""

    def __init__(self, config: SmallCapConfig, *, today: date | None = None) -> None:
        self._config = config
        self._today = today or date.today()

    def size_gap(self, metric: MetricTtm | None) -> str | None:
        """The cheap rules: they drop most listings before their quarters are read."""
        if metric is None:
            return "no_quarters"
        if not self._config.min_revenue_usd <= metric.revenue < self._config.max_revenue_usd:
            return "revenue"
        if not fresh_ttm(metric, today=self._today, max_age_days=MAX_FILING_AGE_DAYS):
            return "old_filing"
        if metric.shares is None or metric.shares <= 0:
            return "no_shares"
        return None

    def filing_gap(self, filer: Filer) -> str | None:
        gap = self.size_gap(filer.latest)
        if gap is not None or filer.latest is None:
            return gap
        metric = filer.latest
        if filer.deposits is not None and filer.deposits > metric.revenue:
            return "bank"  # its revenue tags leave out the interest it earns (EBC, SOFI)
        oldest = metric.as_of - timedelta(days=91 * self._config.min_quarters)
        recent = {item.period_end for item in filer.quarters if item.period_end > oldest}
        return None if len(recent) >= self._config.min_quarters else "no_quarters"

    def price_gap(
        self,
        shares: Sequence[tuple[date, float]],
        bars: Sequence[DailyBar],
        splits: Sequence[StockSplit],
    ) -> str | None:
        """`shares`: filed counts, oldest first. The last one is enough without splits."""
        if not bars or bars[-1].date < self._today - MAX_BAR_AGE:
            return "not_trading"
        cap = self.market_cap(shares, bars, splits)
        if cap is None:
            return "no_shares"
        if not self._config.min_market_cap_usd <= cap <= self._config.max_market_cap_usd:
            return "market_cap"
        traded = median(bar.close * bar.volume for bar in bars[-TRADED_SESSIONS:])
        return None if traded >= self._config.min_traded_value_usd else "traded_value"

    @staticmethod
    def market_cap(
        shares: Sequence[tuple[date, float]],
        bars: Sequence[DailyBar],
        splits: Sequence[StockSplit],
    ) -> Decimal | None:
        if not shares:
            return None
        basis = ShareBasis([(item.date, item.ratio) for item in splits])
        return bars[-1].close * Decimal(str(basis.adjust(shares)[-1]))


class ScreenReport:
    """Counts per rule, so the operator sees what each threshold costs."""

    def __init__(self) -> None:
        self.out: Counter[str] = Counter()

    def passes(self, gap: str | None) -> bool:
        if gap is not None:
            self.out[gap] += 1
        return gap is None
