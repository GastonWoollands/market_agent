"""One company as it could be read on a past day.

`NameHistory` holds everything stored; `on(day)` is the only way to a `Snapshot`, and a strategy
only gets snapshots. The same path serves today's list and the validation, so a rule cannot
use a price or a filing that came later.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np

from store.repos import quarter_chain

YEAR_AGO_DAYS = (340, 395)
YEAR_SESSIONS = 252
TRADED_SESSIONS = 63
PERIOD_SLACK_DAYS = 7


@dataclass(frozen=True)
class Bars:
    """Oldest first. `close` is split-adjusted, `adj` also counts dividends."""

    days: Sequence[date]
    close: np.ndarray
    adj: np.ndarray
    traded: np.ndarray


@dataclass(frozen=True)
class Snapshot:
    ticker: str
    sector: str | None
    day: date
    last_bar: date
    sessions: int
    close: float
    high: float  # highest close of the last year
    traded_value: float
    quarters: tuple[Any, ...]  # as known on `day`, oldest first
    ttm_revenue: float | None  # stored TTM of the newest quarter, to cross-check a jump
    shares: float | None

    @property
    def market_cap(self) -> float | None:
        return self.close * self.shares if self.shares else None

    @property
    def vs_high(self) -> float:
        return self.close / self.high - 1.0

    def year_ago(self, quarter: Any) -> Any | None:
        low, high = YEAR_AGO_DAYS
        return next(
            (q for q in self.quarters if low <= (quarter.period_end - q.period_end).days <= high),
            None,
        )

    def growth(self, quarter: Any) -> float | None:
        prior = self.year_ago(quarter)
        if prior is None or prior.revenue <= 0:
            return None
        return float(quarter.revenue) / float(prior.revenue) - 1.0

    def last_year(self) -> tuple[Any, ...]:
        """The newest four quarters when none is missing, else empty."""
        rows = self.quarters[-4:]
        if len(rows) < 4 or (rows[-1].period_end - rows[0].period_end).days > 300:
            return ()
        return rows


class NameHistory:
    def __init__(
        self,
        *,
        instrument_id: int,
        ticker: str,
        sector: str | None,
        bars: Bars,
        versions: Sequence[Any] = (),
        ttm: dict[date, tuple[float, float | None]] | None = None,
    ) -> None:
        """`versions`: quarter rows. `ttm`: period end -> (revenue, shares on today's basis)."""
        self.instrument_id = instrument_id
        self.ticker = ticker
        self.sector = sector
        self.bars = bars
        self._versions = sorted(versions, key=lambda row: row.filed_at)
        self._filed = [row.filed_at for row in self._versions]
        self._ttm = ttm or {}

    def _ttm_of(self, end: date) -> tuple[float | None, float | None]:
        """A TTM row has no filing date: it is public once its last quarter is.

        A 52/53-week filer dates the same quarter a few days apart in different filings.
        """
        nearest = min(self._ttm, key=lambda day: abs((day - end).days), default=None)
        if nearest is None or abs((nearest - end).days) > PERIOD_SLACK_DAYS:
            return None, None
        return self._ttm[nearest]

    def on(self, day: date) -> Snapshot | None:
        last = bisect_right(self.bars.days, day)
        if last == 0:
            return None
        known = {r.period_end: r for r in self._versions[: bisect_right(self._filed, day)]}
        quarters = tuple(quarter_chain(list(known.values())))
        revenue, shares = self._ttm_of(quarters[-1].period_end) if quarters else (None, None)
        close = self.bars.close
        return Snapshot(
            ticker=self.ticker,
            sector=self.sector,
            day=day,
            last_bar=self.bars.days[last - 1],
            sessions=last,
            close=float(close[last - 1]),
            high=float(close[max(0, last - YEAR_SESSIONS) : last].max()),
            traded_value=float(np.median(self.bars.traded[max(0, last - TRADED_SESSIONS) : last])),
            quarters=quarters,
            ttm_revenue=revenue,
            shares=shares,
        )
