"""P/E for display on Ticker and Compare (Northstar §9). Never a sleeve or a rank input."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Status = Literal["ok", "loss", "unavailable"]


@dataclass(frozen=True)
class EarningsMultiple:
    """A loss is `loss` ("n/m" on screen); a missing input is `unavailable`. Never negative."""

    value: float | None
    status: Status

    @classmethod
    def of(cls, price: float | None, earnings: float | None) -> EarningsMultiple:
        """Market cap over net income, or price per share over EPS: same ratio."""
        if price is None or price <= 0 or earnings is None:
            return cls(None, "unavailable")
        if earnings <= 0:
            return cls(None, "loss")
        return cls(price / earnings, "ok")
