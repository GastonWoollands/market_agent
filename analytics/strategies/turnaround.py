"""Turnaround: a fallen price and quarterly revenue that goes from falling to growing."""

from __future__ import annotations

from collections.abc import Sequence

from analytics.strategies.base import Check, Strategy
from analytics.strategies.config import TurnaroundRules
from analytics.strategies.history import Snapshot

PRIOR_QUARTERS = 4
# With fewer readable quarters "it was falling" is a guess.
MIN_KNOWN = 3


class Turnaround(Strategy):
    name = "turnaround"
    label = "Turnaround"

    def __init__(self, rules: TurnaroundRules) -> None:
        self._rules = rules

    @property
    def version(self) -> int:
        return self._rules.version

    def checks(self, snap: Snapshot) -> Sequence[Check]:
        rules = self._rules
        latest = snap.quarters[-1] if snap.quarters else None
        growth = snap.growth(latest) if latest is not None else None
        fallen = -snap.vs_high
        return (
            Check.of("fall_from_high", fallen, low=-rules.max_vs_high),
            Check.of("revenue_growing", growth, low=rules.min_growth, high=rules.max_growth),
            Check.of("was_falling", self._falling(snap), low=rules.min_falling_quarters),
            Check.of("margin_change", self._margin_change(snap), low=rules.min_margin_change),
            Check.of("cash_flow", self._cash_flow(snap), low=rules.min_cash_flow),
        )

    def lookalike(self, snap: Snapshot) -> bool:
        return snap.vs_high <= self._rules.max_vs_high

    @staticmethod
    def _falling(snap: Snapshot) -> float | None:
        prior = snap.quarters[-1 - PRIOR_QUARTERS : -1]
        known = [item for row in prior if (item := snap.growth(row)) is not None]
        return None if len(known) < MIN_KNOWN else float(sum(item < 0 for item in known))

    @staticmethod
    def _margin_change(snap: Snapshot) -> float | None:
        latest = snap.quarters[-1] if snap.quarters else None
        prior = snap.year_ago(latest) if latest is not None else None
        if prior is None or None in (latest.ebit, prior.ebit):
            return None
        if latest.revenue <= 0 or prior.revenue <= 0:
            return None
        return float(latest.ebit / latest.revenue) - float(prior.ebit / prior.revenue)

    @staticmethod
    def _cash_flow(snap: Snapshot) -> float | None:
        rows = snap.last_year()
        if not rows or any(row.cfo is None for row in rows):
            return None
        revenue = sum(row.revenue for row in rows)
        return float(sum(row.cfo for row in rows) / revenue) if revenue > 0 else None
