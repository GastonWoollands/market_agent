"""What every strategy shares: who may be read, named checks and the match rule."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

from analytics.strategies.config import EligibleRules
from analytics.strategies.history import Snapshot


@dataclass(frozen=True)
class Check:
    """One rule with the number behind it. `unknown` = an input is missing: never a pass."""

    rule: str
    state: Literal["pass", "fail", "unknown"]
    value: float | None = None
    limit: float | None = None

    @classmethod
    def of(cls, rule: str, value: float | None, *, low: float, high: float | None = None) -> Check:
        if value is None:
            return cls(rule, "unknown", None, low)
        passed = value >= low and (high is None or value <= high)
        return cls(rule, "pass" if passed else "fail", round(value, 6), low)

    def as_json(self) -> dict[str, Any]:
        return asdict(self)


class Eligibility:
    """Data and liquidity rules, the same for a strategy and for the names it is compared with."""

    def __init__(self, rules: EligibleRules) -> None:
        self._rules = rules

    def gap(self, snap: Snapshot | None) -> str | None:
        """The first rule that keeps the name out, or None."""
        rules = self._rules
        if snap is None or snap.sessions < rules.min_sessions:
            return "short_history"
        if (snap.day - snap.last_bar).days > rules.max_bar_age_days:
            return "not_trading"
        if snap.sector is None:
            return "no_sector"
        if snap.sector in rules.exclude_sectors:
            return "sector"
        if snap.traded_value < rules.min_traded_value_usd:
            return "traded_value"
        if not snap.quarters:
            return "no_quarters"
        if (snap.day - snap.quarters[-1].period_end).days > rules.max_quarter_age_days:
            return "old_quarter"
        if snap.market_cap is None:
            return "no_shares"
        return None if self._agrees_with_ttm(snap) else "ttm_mismatch"

    def _agrees_with_ttm(self, snap: Snapshot) -> bool:
        """Some filers alternate revenue tags, which draws a fall and a recovery that never were."""
        rows = snap.last_year()
        if not rows or not snap.ttm_revenue:
            return False
        total = float(sum(row.revenue for row in rows))
        return abs(total / snap.ttm_revenue - 1.0) <= self._rules.max_ttm_gap


class Strategy(ABC):
    name: str
    label: str

    @property
    @abstractmethod
    def version(self) -> int: ...

    @abstractmethod
    def checks(self, snap: Snapshot) -> Sequence[Check]:
        """Every rule, in reading order. The name matches when all of them pass."""

    def matches(self, snap: Snapshot) -> bool:
        return all(check.state == "pass" for check in self.checks(snap))

    @abstractmethod
    def lookalike(self, snap: Snapshot) -> bool:
        """The easy half of the rules only. Beating these names shows the other half adds."""
