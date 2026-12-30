"""Loads `NameHistory` objects for the strategy jobs. Bars and quarters are read once."""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
from sqlalchemy.orm import Session

from analytics.splits import ShareBasis
from analytics.strategies.base import Strategy
from analytics.strategies.config import StrategiesFile
from analytics.strategies.history import Bars, NameHistory
from analytics.strategies.turnaround import Turnaround
from store.repos import (
    bar_series,
    instruments_in_universe,
    instruments_in_universes,
    last_full_price_run,
    metric_ttm_history,
    quarter_versions,
    splits_for_instrument_ids,
)

# No foreign listings: their quarters have no filing date and too few years.
UNIVERSES = ("valuation", "small_cap")
REFRESH_WITH = {"valuation": "`make update-full`", "small_cap": "`make small-caps`"}
ET = ZoneInfo("America/New_York")
# Yahoo is up to 15 minutes late.
CLOSE_IS_FINAL = time(16, 20)
RECENT_BARS = 15
MIN_SHARE = 0.8
MAX_LAG_DAYS = 7
# What every price job downloads (`CHART_RANGE`), less a few days.
REFRESHED_YEARS = timedelta(days=5 * 365 - 5)


def build_strategies(config: StrategiesFile) -> dict[str, Strategy]:
    return {Turnaround.name: Turnaround(config.turnaround)}


class StalePrices(RuntimeError):
    """A universe has no recent complete session, so a reading would mix two dates."""


def last_closed_session(refreshed: datetime) -> date:
    """The newest day whose US close came before the prices were downloaded."""
    local = refreshed.astimezone(ET)
    return local.date() if local.time() >= CLOSE_IS_FINAL else local.date() - timedelta(days=1)


def shared_session(
    last_bars: Mapping[str, Sequence[Sequence[date]]], refreshed: Mapping[str, datetime | None]
) -> date:
    """Newest complete session that most names of every universe have.

    `last_bars`: the bar dates of each name, per universe.
    """
    found: dict[str, date] = {}
    for universe, names in last_bars.items():
        run = refreshed.get(universe)
        if run is None:
            raise StalePrices(f"{universe} has no complete price run")
        closed = last_closed_session(run)
        counts = Counter(day for days in names for day in days[-RECENT_BARS:] if day <= closed)
        common = [day for day, count in counts.items() if count >= MIN_SHARE * len(names)]
        if not common:
            raise StalePrices(f"{universe} has no session shared by most of its names")
        found[universe] = max(common)
    oldest = min(found, key=lambda name: found[name])
    if (max(found.values()) - found[oldest]).days > MAX_LAG_DAYS:
        raise StalePrices(
            f"{oldest} prices stop at {found[oldest]}; run {REFRESH_WITH.get(oldest, 'its job')}"
        )
    return found[oldest]


@dataclass(frozen=True)
class StrategyData:
    names: list[NameHistory]
    session_day: date


def load_strategy_data(session: Session) -> StrategyData:
    names = load_histories(session)
    by_id = {name.instrument_id: name for name in names}
    last_bars = {
        universe: [
            by_id[item.id].bars.days
            for item in instruments_in_universe(session, universe)
            if item.id in by_id
        ]
        for universe in UNIVERSES
    }
    refreshed = {universe: last_full_price_run(session, universe) for universe in UNIVERSES}
    return StrategyData(names, shared_session(last_bars, refreshed))


def load_histories(session: Session, universes: Sequence[str] = UNIVERSES) -> list[NameHistory]:
    names = instruments_in_universes(session, universes)
    ids = [item.id for item in names]
    bars = bar_series(session, ids)
    versions = quarter_versions(session, ids, source="sec")
    ttm = metric_ttm_history(session, ids)
    splits = splits_for_instrument_ids(session, ids)
    out = []
    for item in names:
        if item.id not in bars:
            continue
        # Older bars are no longer refreshed, so a later split leaves them on the old basis.
        days = bars[item.id][0]
        start = bisect_left(days, days[-1] - REFRESHED_YEARS)
        days, close, adj, volume = (column[start:] for column in bars[item.id])
        closes = np.array(close, dtype=float)
        rows = [row for row in ttm.get(item.id, []) if row.source == "sec"]
        counted = [(row.as_of, float(row.shares)) for row in rows if row.shares]
        adjusted = ShareBasis(splits.get(item.id, [])).adjust(counted)
        shares = {day: count for (day, _raw), count in zip(counted, adjusted, strict=True)}
        out.append(
            NameHistory(
                instrument_id=item.id,
                ticker=item.ticker,
                sector=item.sector,
                bars=Bars(
                    days, closes, np.array(adj, dtype=float), closes * np.array(volume, dtype=float)
                ),
                versions=versions.get(item.id, []),
                ttm={row.as_of: (float(row.revenue), shares.get(row.as_of)) for row in rows},
            )
        )
    return out
