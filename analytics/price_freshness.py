"""Which stored names still trade: a last close within a few sessions of the market's.

A delisted or acquired name keeps its history but stops getting bars (Yahoo answers "no
prices" or the old range, and the ingest job still reports no failure). The valuation universe
drops such names, so Ideas never ranks a price that stopped moving. No vendor I/O.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

# A name must have a bar among the market's last N sessions (SPY calendar, today's live bar
# included). A week tolerates a half-day, a holiday and a one-day Yahoo gap.
STALE_SESSIONS = 5


@dataclass(frozen=True)
class PriceFreshness:
    """`cutoff` is the oldest last-bar date a live name may have."""

    cutoff: date

    @classmethod
    def from_sessions(
        cls, sessions: Sequence[date], window: int = STALE_SESSIONS
    ) -> PriceFreshness | None:
        """None while the calendar is shorter than the window: nothing can be called stale."""
        ordered = sorted(set(sessions))
        if len(ordered) < window:
            return None
        return cls(cutoff=ordered[-window])

    def is_stale(self, last_bar: date | None) -> bool:
        """A name with no bar at all is new, not stale: its first Yahoo pull is still to come."""
        return last_bar is not None and last_bar < self.cutoff

    def stale_ids(self, last_bars: Mapping[int, date | None]) -> list[int]:
        """Instrument ids whose last bar is past the cutoff, in id order."""
        return sorted(key for key, day in last_bars.items() if self.is_stale(day))
