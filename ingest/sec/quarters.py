"""Discrete quarters from companyfacts, replayed filing by filing.

Every filing that adds or changes a quarter yields a new version of it, dated by that
filing. The first version is what a reader knew then; the last is the restated number.
Contracted for the strategies (Northstar §9): nothing is known before `filed_at`.

Two rules keep a quarter honest, and leave it unknown when they fail:
- one tag (or tags that report the same number) for a whole fiscal year;
- a difference of two year-to-date spans only when both count the same businesses.
"""

from __future__ import annotations

from bisect import insort
from collections import defaultdict
from collections.abc import Callable, Iterable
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
    REVENUE_CONCEPTS,
    SIZED_REVENUE,
    pad_cik,
)
from ingest.sec.xbrl import as_date, as_decimal, unit_rows
from store.canonical import MetricQuarter

# Ten years of prices, and two before them: a growth rate and the quarters it is compared with.
HISTORY_YEARS = 12
# Twelve to seventeen weeks: a two-month stub after a new fiscal year is not a quarter.
QUARTER_DAYS = (80, 120)
QUARTER_LENGTH = 91
# Two filings of one period that differ by more than this are on different bases.
RECAST_SHARE = Decimal("0.01")
# A recast reaches the nine months up to nine months after the year (10-K, then the 10-Q).
RECAST_CYCLE = timedelta(days=300)
YEAR = timedelta(days=365)
_SLACK = timedelta(days=PERIOD_SLACK_DAYS)
Concept = tuple[str, str]
Filing = tuple[date, str]  # (filed, accession): two filings can share a day


@dataclass(frozen=True)
class _Row:
    """One tagged duration in one filing. `rank` is the tag's place among its synonyms."""

    filing: Filing
    start: date
    end: date
    value: Decimal
    rank: int

    @property
    def filed(self) -> date:
        return self.filing[0]

    @property
    def days(self) -> int:
        return (self.end - self.start).days


@dataclass(frozen=True)
class _Span:
    """The latest row of one period, with the dates its value or its basis moved."""

    row: _Row
    opened: date
    values: tuple[Decimal, ...]  # every number filed for it
    touched: date | None = None  # any change of value
    moved: date | None = None  # a change of basis, or first filed on a new one


@dataclass(frozen=True)
class _Quarter:
    value: Decimal
    since: date
    ranks: frozenset[int]


def _same(new: Decimal, old: Decimal) -> bool:
    return abs(new - old) <= RECAST_SHARE * abs(old)


def _is_quarter(start: date, end: date) -> bool:
    lo, hi = QUARTER_DAYS
    return lo <= (end - start).days <= hi


def _one_basis(low: _Span, high: _Span, low_on: date | None, high_on: date | None) -> bool:
    """Whether two spans of one year count the same businesses after these changes."""
    if low_on is not None and high_on is not None and abs(low_on - high_on) <= RECAST_CYCLE:
        return True
    if high_on is None or (low_on is not None and low_on > high_on):
        return low_on is None or high.row.filed >= low_on
    return low.row.filed >= high_on


class _Series:
    """Quarters of one tag, or of tags that agree, as filings arrive."""

    def __init__(self, *, floor: Decimal | None, agree: Callable[[int, int], bool]) -> None:
        self._floor = floor
        self._agree = agree
        self._spans: dict[tuple[date, date], _Span] = {}
        self._ends: dict[date, list[date]] = defaultdict(list)  # start -> ends
        self._quarters: dict[date, _Quarter] = {}

    def quarter(self, end: date) -> _Quarter | None:
        return self._quarters.get(end)

    def span_value(self, start: date, end: date) -> Decimal | None:
        span = self._spans.get((start, end))
        return None if span is None else span.row.value

    def apply(self, rows: Iterable[_Row]) -> None:
        taken = [row for row in rows if self._hold(row)]
        for row in taken:
            self._open_on_new_basis(row)
        reported: set[date] = set()
        for row in taken:
            if _is_quarter(row.start, row.end):
                known = self._quarters.get(row.end)
                if known is not None and known.value and not row.value:
                    continue  # a zero placeholder (XRAY), the spans still tell the quarter
                if known is None or known.value != row.value:
                    known = _Quarter(row.value, row.filed, frozenset({row.rank}))
                    self._quarters[row.end] = known
                reported.add(row.end)
        for row in taken:
            ends = self._ends[row.start]
            index = ends.index(row.end)
            for low, high in pairwise(ends[max(0, index - 1) : index + 2]):
                if high not in reported:
                    self._subtract(row.start, low, high, row.filed)

    def _hold(self, row: _Row) -> bool:
        key = (row.start, row.end)
        held = self._spans.get(key)
        if held is None:
            insort(self._ends[row.start], row.end)
            self._spans[key] = _Span(row, row.filed, (row.value,))
            return True
        if row.rank > held.row.rank or (row.value and row.value == -held.row.value):
            return False  # PVH refiled its cash flow with the sign flipped
        if row.value == held.row.value:
            self._spans[key] = replace(held, row=row)
            return True
        moved = held.moved
        if not _same(row.value, held.row.value):
            # Back to a number filed before (CHD, after a pro forma): no new basis.
            back = any(_same(row.value, value) for value in held.values)
            moved = None if back else row.filed
        values = (*held.values, row.value)
        self._spans[key] = replace(held, row=row, values=values, touched=row.filed, moved=moved)
        return True

    def _open_on_new_basis(self, row: _Row) -> None:
        """A period first filed next to a changed prior year is already on the new basis."""
        span = self._spans[(row.start, row.end)]
        if span.moved is not None:
            return
        for (start, end), prior in self._spans.items():
            if (
                prior.moved == row.filed
                and prior.touched == row.filed
                and abs(row.start - YEAR - start) <= _SLACK
                and abs(row.end - YEAR - end) <= _SLACK
            ):
                self._spans[(row.start, row.end)] = replace(span, moved=row.filed)
                return

    def _subtract(self, start: date, low: date, high: date, filed: date) -> None:
        """The quarter `low`..`high` as a difference of two year-to-date spans."""
        if not _is_quarter(low, high):
            return
        first, last = self._spans[(start, low)], self._spans[(start, high)]
        if first.row.rank != last.row.rank and not self._agree(first.row.rank, last.row.rank):
            return
        known = self._quarters.get(high)
        value = last.row.value - first.row.value
        if known is None:
            # A comparative that arrives after the longer span waits for it to be filed again.
            usable = first.opened <= last.row.filed and _one_basis(
                first, last, first.moved, last.moved
            )
            if first.moved is not None and first.moved > last.row.filed:
                # Recast after the year was filed: the same recast, or a later one (HON)?
                usable = usable and self._adds_up(start, high, value)
        else:
            changes = [span.touched for span in (first, last) if span.touched is not None]
            usable = (
                any(day > known.since for day in changes)
                and _one_basis(first, last, first.touched, last.touched)
                and (self._follows(first, last) or self._adds_up(start, high, value))
            )
        if not usable or (self._floor is not None and value < self._floor):
            return
        if known is None or known.value != value:
            ranks = frozenset({first.row.rank, last.row.rank})
            self._quarters[high] = _Quarter(value, filed, ranks)

    def _follows(self, first: _Span, last: _Span) -> bool:
        """The longer span changed last, after the quarter before it took the same change.

        A unit sold in the third quarter: the first half is never restated, so the year does
        not add up, yet the third and fourth quarters are both right (DOV).
        """
        if last.touched is None:
            return False
        if first.touched is None:
            return True
        before = self._quarters.get(first.row.end)
        return (
            first.touched <= last.touched and before is not None and before.since >= first.touched
        )

    def _adds_up(self, start: date, high: date, value: Decimal) -> bool:
        """Whether the year so far still equals its quarters with this one revised.

        Without it a fourth quarter could move while the third stays on the old basis (GEO).
        """
        parts = [item.value for end, item in self._quarters.items() if start < end < high]
        if len(parts) + 1 != round((high - start).days / QUARTER_LENGTH):
            return False
        gap = abs(sum(parts, value) - self._spans[(start, high)].row.value)
        return gap <= RECAST_SHARE * sum(map(abs, parts), abs(value))


class _Line:
    """One income or cash-flow line, read from one of its synonym tags per fiscal year."""

    def __init__(
        self,
        facts: dict[str, Any],
        concepts: tuple[Concept, ...],
        *,
        since: date,
        sized: frozenset[Concept] = frozenset(),
        floor: Decimal | None = None,
        flip: bool = False,
    ) -> None:
        """`sized`: tags where the larger is the total. `floor`: the least a quarter can be.
        `flip`: some filers tag this outflow with a minus sign."""
        self._sized = frozenset(rank for rank, item in enumerate(concepts) if item in sized)
        self._agreement: dict[tuple[int, int], bool] = {}
        self._tags = [_Series(floor=floor, agree=self._agree) for _ in concepts]
        self._merged = _Series(floor=floor, agree=self._agree)
        self._full_years: dict[Decimal, list[date]] = defaultdict(list)
        self._year_of: dict[date, date] = {}  # quarter end -> start of its fiscal year
        # Start of the fiscal year -> its tag, and the days of the span that chose it.
        self._chosen: dict[date, tuple[int, int]] = {}
        self._values: dict[date, Decimal] = {}
        self.filings: dict[Filing, list[_Row]] = defaultdict(list)
        for rank, (taxonomy, concept) in enumerate(concepts):
            for raw in unit_rows(facts, taxonomy, concept, ("USD",)):
                row = _parse(raw, rank)
                if row is None or row.end < since:
                    continue
                if flip:
                    row = replace(row, value=abs(row.value))
                if floor is None or row.value >= floor:
                    self.filings[row.filing].append(row)

    def settle(self, filing: Filing, starts: _Calendar, ends: _Calendar) -> None:
        """Put one filing's rows on the shared period dates, one value per tag and period."""
        if filing not in self.filings:
            return
        best: dict[tuple[int, date, date], _Row] = {}
        for raw in self.filings[filing]:
            row = replace(raw, start=starts.settle(raw.start), end=ends.settle(raw.end))
            key = (row.rank, row.start, row.end)
            # Two values for one period in one filing: a part next to the total (NTAP).
            if key not in best or abs(row.value) > abs(best[key].value):
                best[key] = row
        self.filings[filing] = list(best.values())

    def value(self, end: date) -> Decimal | None:
        return self._values.get(end)

    def apply(self, filing: Filing) -> set[date]:
        """Take one filing; return the quarter ends whose value changed."""
        rows = self.filings.get(filing)
        if not rows:
            return set()
        for row in rows:
            if row.value and row.days >= ANNUAL_DAYS[0]:
                self._full_years[row.value].append(row.end)
        rows = [row for row in rows if not self._is_mistagged(row, rows)]
        self._compare_tags(rows)
        self._merged.apply(rows)
        for rank, series in enumerate(self._tags):
            series.apply(row for row in rows if row.rank == rank)
        for row in rows:
            self._year_of[row.end] = min(row.start, self._year_of.get(row.end, row.start))
        changed: set[date] = set()
        for year in {self._year_of[row.end] for row in rows}:
            changed |= self._read_year(
                year, [r for r in rows if self._year_of[r.end] == year], {r.rank for r in rows}
            )
        return changed

    def _read_year(self, year: date, rows: list[_Row], used: set[int]) -> set[date]:
        ends = [end for end, start in self._year_of.items() if start == year]
        longest = max(row.days for row in rows)
        best = self._best([row for row in rows if row.days >= longest - PERIOD_SLACK_DAYS])
        rank = self._choose(year, ends, rows, used, best, longest)
        if self._chosen.get(year, (None, 0))[0] != rank or longest > self._chosen[year][1]:
            self._chosen[year] = (rank, longest)
        changed = set()
        for end in ends:
            value, known = self._quarter(rank, end), self._values.get(end)
            if value is None or value == known:
                continue
            total = self._quarter(best, end)
            if known is not None and total is not None and best != rank and _same(total, known):
                continue  # the held tag now carries one part of the known total (IREN)
            self._values[end] = value
            changed.add(end)
        return changed

    def _choose(
        self,
        year: date,
        ends: list[date],
        rows: list[_Row],
        used: set[int],
        best: int,
        longest: int,
    ) -> int:
        """The tag to read this fiscal year from, after one more filing."""
        held, chosen_on = self._chosen.get(year, (best, 0))
        if held == best:
            return best
        carried = any(row.rank == held for row in rows)
        if self._agree(held, best):
            # Equal here, but the other tag's earlier spans may be mis-scaled (PLXS).
            return held if carried else best
        if carried and longest < chosen_on - PERIOD_SLACK_DAYS:
            return held  # one quarter does not overrule the full year (DVN)
        if held in used and not carried:
            return held  # the filer still uses the held tag: this one is a part of it
        # Different numbers: move the whole year to the new tag, or none of it.
        pairs = [
            (self._quarter(best, end), self._values.get(end, self._quarter(held, end)))
            for end in ends
        ]
        pairs = [(new, old) for new, old in pairs if old is not None]
        if any(new is None for new, _old in pairs):
            return held
        if self._sized:
            return best  # a revenue tag left behind is a change of definition (PM, MA)
        # Elsewhere a fraction of the held numbers is a part of them (MTDR capex).
        part = 2 * sum(abs(new) for new, _old in pairs) < sum(abs(old) for _new, old in pairs)
        return held if part else best

    def _best(self, rows: list[_Row]) -> int:
        """The total before its part, then the synonym order."""
        rows = sorted(rows, key=lambda row: row.rank)
        sized = [row for row in rows if row.rank in self._sized]
        if not sized:
            return rows[0].rank
        top = max(sized, key=lambda row: row.value)
        # Gross of excise tax is a fallback (BF-A), unless the other tag is a fraction (CPS).
        others = [row for row in rows if row.rank not in self._sized and row.value > 2 * top.value]
        return others[0].rank if others else top.rank

    def _quarter(self, rank: int, end: date) -> Decimal | None:
        own = self._tags[rank].quarter(end)
        if own is not None:
            return own.value
        merged = self._merged.quarter(end)
        if merged is not None and all(self._agree(rank, other) for other in merged.ranks):
            return merged.value
        return None

    def _agree(self, one: int, other: int) -> bool:
        return one == other or self._agreement.get((min(one, other), max(one, other)), False)

    def _compare_tags(self, rows: list[_Row]) -> None:
        """Whether two tags report the same number, on the periods this filing lets us see.

        A tag refiled alone with a new value is a restatement, not a disagreement.
        """
        filed = {(row.rank, row.start, row.end): row.value for row in rows}
        seen: dict[tuple[int, int], bool] = {}
        for row in rows:
            for rank, series in enumerate(self._tags):
                if rank == row.rank:
                    continue
                other = filed.get((rank, row.start, row.end))
                if other is None:
                    if self._tags[row.rank].span_value(row.start, row.end) is not None:
                        continue
                    other = series.span_value(row.start, row.end)
                if other is not None:
                    pair = (min(rank, row.rank), max(rank, row.rank))
                    seen[pair] = seen.get(pair, True) and _same(row.value, other)
        self._agreement.update(seen)

    def _is_mistagged(self, row: _Row, rows: list[_Row]) -> bool:
        if _is_quarter(row.start, row.end):
            # Some 10-Ks tag the full year as the fourth quarter (ORCL, AZZ).
            return any(abs(end - row.end) <= _SLACK for end in self._full_years.get(row.value, ()))
        # The reverse: a comparative year that holds the quarter's number (FIX).
        held = self._tags[row.rank].span_value(row.start, row.end)
        return (
            held is not None
            and not _same(row.value, held)
            and any(
                other.rank == row.rank and other.value == row.value and other.days < row.days
                for other in rows
            )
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
    return _Row((filed, str(raw.get("accn") or "")), start, end, value, rank)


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
        # Some bulk entries have no CIK; the TTM parser returns nothing for them too.
        self._cik = pad_cik(payload["cik"]) if payload.get("cik") is not None else None
        self._start = (today or date.today()) - timedelta(days=HISTORY_YEARS * 365)
        facts = payload.get("facts")
        facts = facts if isinstance(facts, dict) else {}
        # The first quarters need their own year and the year before, to notice a recast.
        since = self._start - timedelta(days=2 * ANNUAL_DAYS[1])
        # Revenue has no zero quarters: a zero is a placeholder tag (CPS) or a typo (DOUG).
        cent, zero = Decimal("0.01"), Decimal(0)
        self._lines = {
            "revenue": _Line(facts, REVENUE_CONCEPTS, since=since, sized=SIZED_REVENUE, floor=cent),
            "gross_profit": _Line(facts, GROSS_PROFIT_CONCEPTS, since=since),
            "ebit": _Line(facts, EBIT_CONCEPTS, since=since),
            "cfo": _Line(facts, CFO_CONCEPTS, since=since),
            "capex": _Line(facts, CAPEX_CONCEPTS, since=since, floor=zero, flip=True),
        }

    def versions(self) -> list[MetricQuarter]:
        if self._cik is None:
            return []
        filings = sorted({filing for line in self._lines.values() for filing in line.filings})
        starts, ends = _Calendar(), _Calendar()
        for filing in filings:
            for line in self._lines.values():
                line.settle(filing, starts, ends)
        out: dict[tuple[date, date], MetricQuarter] = {}
        last: dict[date, dict[str, Decimal | None]] = {}
        for filing in filings:
            changed: set[date] = set()
            for line in self._lines.values():
                changed |= line.apply(filing)
            for end in sorted(changed):
                values = {name: line.value(end) for name, line in self._lines.items()}
                if end < self._start or values["revenue"] is None or values == last.get(end):
                    continue
                last[end] = values
                # Two filings on one day: the second is what a reader had that night.
                out[(end, filing[0])] = MetricQuarter(
                    cik=self._cik, period_end=end, filed_at=filing[0], **values
                )
        return list(out.values())
