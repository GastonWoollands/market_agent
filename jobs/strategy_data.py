"""Loads `NameHistory` objects for the strategy jobs. Bars and quarters are read once."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from sqlalchemy.orm import Session

from analytics.splits import ShareBasis
from analytics.strategies.base import Strategy
from analytics.strategies.config import StrategiesFile
from analytics.strategies.history import Bars, NameHistory
from analytics.strategies.turnaround import Turnaround
from store.repos import (
    bar_series,
    instruments_in_universes,
    metric_ttm_history,
    quarter_versions,
    splits_for_instrument_ids,
)

# No foreign listings: their quarters have no filing date and too few years.
UNIVERSES = ("valuation", "small_cap")


def build_strategies(config: StrategiesFile) -> dict[str, Strategy]:
    return {Turnaround.name: Turnaround(config.turnaround)}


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
        days, close, adj, volume = bars[item.id]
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
