"""Discrete quarters from companyfacts, replayed filing by filing.

Every filing that adds or changes a quarter yields a new version of it, dated by that
filing. The first version is what a reader knew then; the last is the restated number.
Contracted for the strategies (Northstar §9): nothing is known before `filed_at`.
"""

from __future__ import annotations

from bisect import insort
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Any

from ingest.sec.parse import (
    ANNUAL_DAYS,
    CAPEX_CONCEPTS,
    CFO_CONCEPTS,
    EBIT_CONCEPTS,
    GROSS_PROFIT_CONCEPTS,
    PERIOD_FORMS,
    PERIOD_SLACK_DAYS,
    QUARTER_DAYS,
    REVENUE_CONCEPTS,
    SIZED_REVENUE,
    pad_cik,
)
from ingest.sec.xbrl import as_date, as_decimal, unit_rows
from store.canonical import MetricQuarter

HISTORY_YEARS = 7
# Two filings of one period that differ by more than this are on different bases.
RECAST_SHARE = Decimal("0.01")
YEAR = timedelta(days=365)
_SLACK = timedelta(days=PERIOD_SLACK_DAYS)
Concept = tuple[str, str]
Span = tuple[date, date]


@dataclass(frozen=True)
class _Row:
    """One tagged duration in one filing. `rank` is the tag's place among its synonyms."""

    filed: date
    start: date
    end: date
    value: Decimal
    rank: int

    @property
    def days(self) -> int:
        return (self.end - self.start).days


@dataclass(frozen=True)
class _Held:
    """The latest row of one period, and how its basis moved."""

    row: _Row
    opened_recast: bool = False  # its first filing also changed the year before
    refiled: bool = False
    changed_on: date | None = None  # last filing that changed its value

    def on_basis_of(self, other: _Held) -> bool:
        """Whether both periods count the same businesses, so they can be subtracted."""
        if self.refiled and other.refiled:
            return (self.changed_on is None) == (other.changed_on is None)
        return self._moved() == other._moved()

    def _moved(self) -> bool:
        return self.opened_recast or self.changed_on is not None


@dataclass(frozen=True)
class _Quarter:
    value: Decimal
    # The two year-to-date values behind it, when they are known.
    spans: tuple[Decimal, Decimal] | None
    seen: date  # last filing that carried it


def _same(new: Decimal, old: Decimal) -> bool:
    return abs(new - old) <= RECAST_SHARE * abs(old)


def _is_quarter(start: date, end: date) -> bool:
    lo, hi = QUARTER_DAYS
    return lo <= (end - start).days <= hi


class _Series:
    """Quarters of one tag, or of several synonyms merged, as filings arrive."""

    def __init__(self, *, signed: bool = True) -> None:
        self._signed = signed
        self._held: dict[Span, _Held] = {}
        self._ends: dict[date, list[date]] = defaultdict(list)  # start -> ends
        self._quarters: dict[date, _Quarter] = {}

    def quarter(self, end: date) -> _Quarter | None:
        return self._quarters.get(end)

    def known(self) -> dict[date, _Quarter]:
        return dict(self._quarters)

    def apply(self, rows: Iterable[_Row]) -> set[date]:
        """Take the rows of one filing date; return the quarter ends it carries or changes."""
        taken = [row for row in rows if self._hold(row)]
        for row in taken:
            self._mark_basis(row)
        carried: set[date] = set()
        # Reported quarters first: a difference never replaces one from the same filing.
        for row in taken:
            if _is_quarter(row.start, row.end):
                self._quarters[row.end] = _Quarter(row.value, self._spans_of(row), row.filed)
                carried.add(row.end)
        for row in taken:
            ends = self._ends[row.start]
            index = ends.index(row.end)
            for low, high in pairwise(ends[max(0, index - 1) : index + 2]):
                if high not in carried and self._subtract(row.start, low, high, row.filed):
                    carried.add(high)
        return carried

    def _hold(self, row: _Row) -> bool:
        span = (row.start, row.end)
        held = self._held.get(span)
        if held is not None and row.rank > held.row.rank:
            return False
        if held is None:
            insort(self._ends[row.start], row.end)
        if held is None or row.rank < held.row.rank:
            self._held[span] = _Held(row)
        elif _same(row.value, held.row.value):
            self._held[span] = replace(held, row=row, refiled=True)
        else:
            self._held[span] = replace(held, row=row, refiled=True, changed_on=row.filed)
        return True

    def _mark_basis(self, row: _Row) -> None:
        """A new period opens on a new basis when its filing also changes the year before."""
        held = self._held[(row.start, row.end)]
        if held.refiled:
            return
        for (start, end), prior in self._held.items():
            if (
                prior.changed_on == row.filed
                and abs(row.start - YEAR - start) <= _SLACK
                and abs(row.end - YEAR - end) <= _SLACK
            ):
                self._held[(row.start, row.end)] = replace(held, opened_recast=True)
                return

    def _spans_of(self, row: _Row) -> tuple[Decimal, Decimal] | None:
        """Year-to-date values around a reported quarter, to notice when both are recast."""
        for start, ends in self._ends.items():
            if start < row.start - _SLACK and row.end in ends:
                for low in ends:
                    if low < row.end and abs(low - row.start) <= _SLACK:
                        return self._held[(start, low)].row.value, self._held[
                            (start, row.end)
                        ].row.value
        return None

    def _subtract(self, start: date, low: date, high: date, filed: date) -> bool:
        """Set the quarter `low`..`high` when both year-to-date spans are on one basis."""
        if not _is_quarter(low, high):
            return False
        first, last = self._held[(start, low)], self._held[(start, high)]
        spans = (first.row.value, last.row.value)
        value = spans[1] - spans[0]
        known = self._quarters.get(high)
        if known is None:
            # A full year without a sold unit minus nine months with it is not a quarter.
            usable = first.on_basis_of(last)
        elif known.spans is None:
            usable = False
        else:
            # Known already: only a change in both spans is a restated quarter.
            usable = not any(map(_same, spans, known.spans))
            if not usable:
                if last.row.filed == filed and _same(spans[1], known.spans[1]):
                    self._quarters[high] = replace(known, seen=filed)
                    return True
                return False
        if not usable or (value <= 0 and not self._signed):
            return False
        self._quarters[high] = _Quarter(value, spans, filed)
        return True


@dataclass(frozen=True)
class _Pick:
    """The quarter a line shows and the series it came from."""

    value: Decimal
    index: int


class _Line:
    """One income or cash-flow line across its synonym tags."""

    def __init__(
        self,
        facts: dict[str, Any],
        concepts: tuple[Concept, ...],
        *,
        since: date,
        sized: frozenset[Concept] = frozenset(),
        signed: bool = True,
        flip: bool = False,
    ) -> None:
        """`sized`: tags where the larger is the total. `flip`: some filers tag it negative."""
        self._sized = frozenset(rank for rank, item in enumerate(concepts) if item in sized)
        # One series per tag, then all of them merged for filers that switch tags mid-year.
        self._series = [_Series(signed=signed) for _ in (*concepts, None)]
        self._longer: dict[Decimal, list[date]] = defaultdict(list)
        self._picks: dict[date, _Pick] = {}
        self.filings: dict[date, list[_Row]] = defaultdict(list)
        for rank, (taxonomy, concept) in enumerate(concepts):
            for raw in unit_rows(facts, taxonomy, concept, ("USD",)):
                row = _parse(raw, rank)
                if row is None or row.end < since:
                    continue
                if flip:
                    row = replace(row, value=abs(row.value))
                # Zero revenue is a placeholder tag (CPS), zero capex is a fact.
                if not signed and (row.value < 0 or (sized and not row.value)):
                    continue
                self.filings[row.filed].append(row)

    def settle(self, filed: date, starts: _Calendar, ends: _Calendar) -> None:
        """Put one filing's rows on the shared period dates, one value per tag and period."""
        if filed not in self.filings:
            return
        best: dict[tuple[int, date, date], _Row] = {}
        for raw in self.filings[filed]:
            row = replace(raw, start=starts.settle(raw.start), end=ends.settle(raw.end))
            key = (row.rank, row.start, row.end)
            # Two values for one period in one filing: a part next to the total (NTAP).
            if key not in best or abs(row.value) > abs(best[key].value):
                best[key] = row
        self.filings[filed] = list(best.values())

    def value(self, end: date) -> Decimal | None:
        pick = self._picks.get(end)
        return None if pick is None else pick.value

    def apply(self, filed: date) -> set[date]:
        """Take one filing date; return the quarter ends whose value changed."""
        rows = self.filings.get(filed)
        if not rows:
            return set()
        for row in rows:
            if row.value and row.days > QUARTER_DAYS[1]:
                self._longer[row.value].append(row.end)
        rows = [row for row in rows if not self._repeats_longer_span(row)]
        used = {row.rank for row in rows}
        before = {index: series.known() for index, series in enumerate(self._series)}
        carried: dict[date, list[int]] = defaultdict(list)
        for index, series in enumerate(self._series):
            merged = index == len(self._series) - 1
            for end in series.apply(row for row in rows if merged or row.rank == index):
                carried[end].append(index)
        changed: set[date] = set()
        for end, indexes in carried.items():
            pick = self._choose(end, indexes, used, before)
            if pick != self._picks.get(end):
                self._picks[end] = pick
                changed.add(end)
        return changed

    def _choose(
        self,
        end: date,
        carried: list[int],
        used: set[int],
        before: dict[int, dict[date, _Quarter]],
    ) -> _Pick:
        """The best tag this filing carries, unless it is only a part of the one held."""
        best = min(
            (_Pick(self._series[index].quarter(end).value, index) for index in carried),
            key=self._order,
        )
        held = self._picks.get(end)
        if held is None or held.index in carried or self._order(best) < self._order(held):
            return best
        if self._tier(best.index) > self._tier(held.index):
            return held
        # The held tag is not in this filing for this quarter. The new value stands when both
        # tags used to agree (one line, two names) or the filer no longer uses the held one.
        earlier = before[best.index].get(end)
        if held.index not in used or (earlier is not None and _same(earlier.value, held.value)):
            return best
        return held

    def _order(self, pick: _Pick) -> tuple[int, Decimal, int]:
        """Own tags before merged ones; a total before its part; then the synonym order."""
        size = -pick.value if pick.index in self._sized else Decimal(0)
        return self._tier(pick.index), size, pick.index

    def _tier(self, index: int) -> int:
        if index == len(self._series) - 1:
            return 2
        return 0 if not self._sized or index in self._sized else 1

    def _repeats_longer_span(self, row: _Row) -> bool:
        """Some 10-Ks tag the full year as the fourth quarter (ORCL, AZZ)."""
        return _is_quarter(row.start, row.end) and any(
            abs(end - row.end) <= _SLACK for end in self._longer.get(row.value, ())
        )


def _parse(raw: dict[str, Any], rank: int) -> _Row | None:
    start, end = as_date(raw.get("start")), as_date(raw.get("end"))
    filed, value = as_date(raw.get("filed")), as_decimal(raw.get("val"))
    if start is None or end is None or filed is None or value is None:
        return None
    if not 0 < (end - start).days <= ANNUAL_DAYS[1]:
        return None
    if not str(raw.get("form") or "").startswith(PERIOD_FORMS):
        return None
    return _Row(filed, start, end, value, rank)


class _Calendar:
    """Maps a period boundary to the first date it was filed under.

    52/53-week filers tag one period as ending on the 29th in one filing and on the 31st in
    another; left apart, a comparative would read as a new quarter filed a year late.
    """

    def __init__(self) -> None:
        self._known: list[date] = []

    def settle(self, day: date) -> date:
        for known in self._known:
            if abs(known - day) <= _SLACK:
                return known
        self._known.append(day)
        return day


class QuarterHistory:
    """Replays one company's filings into dated versions of its quarters."""

    def __init__(self, payload: dict[str, Any], *, today: date | None = None) -> None:
        self._cik = pad_cik(payload["cik"])
        self._start = (today or date.today()) - timedelta(days=HISTORY_YEARS * 365)
        facts = payload.get("facts")
        facts = facts if isinstance(facts, dict) else {}
        # Year-to-date spans that end before the window still feed its first quarters.
        since = self._start - timedelta(days=ANNUAL_DAYS[1])
        self._lines = {
            "revenue": _Line(
                facts, REVENUE_CONCEPTS, since=since, sized=SIZED_REVENUE, signed=False
            ),
            "gross_profit": _Line(facts, GROSS_PROFIT_CONCEPTS, since=since),
            "ebit": _Line(facts, EBIT_CONCEPTS, since=since),
            "cfo": _Line(facts, CFO_CONCEPTS, since=since),
            "capex": _Line(facts, CAPEX_CONCEPTS, since=since, signed=False, flip=True),
        }

    def versions(self) -> list[MetricQuarter]:
        out: list[MetricQuarter] = []
        last: dict[date, dict[str, Decimal | None]] = {}
        dates = sorted({filed for line in self._lines.values() for filed in line.filings})
        starts, ends = _Calendar(), _Calendar()
        for filed in dates:
            for line in self._lines.values():
                line.settle(filed, starts, ends)
        for filed in dates:
            changed: set[date] = set()
            for line in self._lines.values():
                changed |= line.apply(filed)
            for end in sorted(changed):
                if end < self._start:
                    continue
                values = {name: line.value(end) for name, line in self._lines.items()}
                if values["revenue"] is None or values == last.get(end):
                    continue
                last[end] = values
                out.append(
                    MetricQuarter(
                        cik=self._cik,
                        period_end=end,
                        filed_at=filed,
                        **values,
                    )
                )
        return out
