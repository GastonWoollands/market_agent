"""Discrete quarters from companyfacts, replayed filing by filing.

Every filing that adds or changes a quarter yields a new version of it, dated by that
filing. The first version is what a reader knew then; the last is the restated number.
Contracted for the strategies (Northstar §9): nothing is known before `filed_at`.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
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
# A filing that changes an already filed period by more than this is on a new basis.
RECAST_SHARE = Decimal("0.01")
Concept = tuple[str, str]


@dataclass(frozen=True)
class _Row:
    """One tagged duration in one filing. `rank` is the tag's place among its synonyms."""

    filed: date
    start: date
    end: date
    value: Decimal
    rank: int


@dataclass(frozen=True)
class _Quarter:
    value: Decimal
    filed: date


class _Series:
    """Quarters of one tag, or of several synonyms merged, as filings arrive."""

    def __init__(self, *, signed: bool = True) -> None:
        self._signed = signed
        self._spans: dict[date, dict[date, _Row]] = defaultdict(dict)  # start -> end -> row
        self._quarters: dict[date, _Quarter] = {}
        self._recasts: list[tuple[date, date]] = []  # (filed, end of the period changed)

    def value(self, end: date) -> Decimal | None:
        quarter = self._quarters.get(end)
        return None if quarter is None else quarter.value

    def apply(self, rows: Iterable[_Row]) -> set[date]:
        """Take the rows of one filing date; return the quarter ends they may change."""
        touched: set[tuple[date, date]] = set()
        for row in rows:
            ends = self._spans[row.start]
            held = ends.get(row.end)
            if held is not None and _recast(held, row):
                self._recasts.append((row.filed, row.end))
            if held is None or row.rank <= held.rank:
                ends[row.end] = row
                touched.add((row.start, row.end))
        changed: set[date] = set()
        # Reported quarters first: a difference never replaces one.
        for start, end in sorted(touched, key=lambda item: item[1] - item[0]):
            row = self._spans[start][end]
            if _is_quarter(start, end):
                self._quarters[end] = _Quarter(row.value, row.filed)
                changed.add(end)
        for start, end in touched:
            ends = sorted(self._spans[start])
            index = ends.index(end)
            for low, high in zip(ends[max(0, index - 1) :], ends[index : index + 2], strict=False):
                if low < high and self._difference(start, low, high):
                    changed.add(high)
        return changed

    def _difference(self, start: date, low: date, high: date) -> bool:
        """Set the quarter `low`..`high` as a difference of two year-to-date spans."""
        lo, hi = QUARTER_DAYS
        if not lo <= (high - low).days <= hi:
            return False
        first, last = self._spans[start][low], self._spans[start][high]
        held = self._quarters.get(high)
        # Once known it changes only when both spans were filed again: a restated 3M taken
        # from a 6M still on the old basis is not a quarter anybody reported.
        if held is not None and min(first.filed, last.filed) <= held.filed:
            return False
        older, newer = sorted((first.filed, last.filed))
        if held is None and any(
            older < filed <= newer and end <= start + timedelta(days=PERIOD_SLACK_DAYS)
            for filed, end in self._recasts
        ):
            # The later filing changed prior years too: a full year without a sold unit minus
            # nine months with it is not a quarter. Known once next year's filings refile it.
            return False
        value = last.value - first.value
        if value < 0 and not self._signed:
            return False
        self._quarters[high] = _Quarter(value, max(first.filed, last.filed))
        return True


def _recast(held: _Row, row: _Row) -> bool:
    changed = abs(row.value - held.value) > RECAST_SHARE * abs(held.value)
    return changed and held.rank == row.rank and held.filed < row.filed


def _is_quarter(start: date, end: date) -> bool:
    lo, hi = QUARTER_DAYS
    return lo <= (end - start).days <= hi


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
    ) -> None:
        self._sized = [rank for rank, concept in enumerate(concepts) if concept in sized]
        self._tags = [_Series(signed=signed) for _ in concepts]
        self._merged = _Series(signed=signed)
        self._longer: dict[Decimal, list[date]] = defaultdict(list)
        self.filings: dict[date, list[_Row]] = defaultdict(list)
        for rank, (taxonomy, concept) in enumerate(concepts):
            for raw in unit_rows(facts, taxonomy, concept, ("USD",)):
                row = _parse(raw, rank)
                if row is None or row.end < since or (row.value < 0 and not signed):
                    continue
                self.filings[row.filed].append(row)

    def settle(self, filed: date, starts: _Calendar, ends: _Calendar) -> None:
        if filed in self.filings:
            self.filings[filed] = [
                replace(row, start=starts.settle(row.start), end=ends.settle(row.end))
                for row in self.filings[filed]
            ]

    def apply(self, filed: date) -> set[date]:
        rows = self.filings.get(filed)
        if not rows:
            return set()
        for row in rows:
            if row.value and (row.end - row.start).days > QUARTER_DAYS[1]:
                self._longer[row.value].append(row.end)
        rows = [row for row in rows if not self._repeats_longer_span(row)]
        changed = self._merged.apply(rows)
        for rank, series in enumerate(self._tags):
            changed |= series.apply(row for row in rows if row.rank == rank)
        return changed

    def _repeats_longer_span(self, row: _Row) -> bool:
        """Some 10-Ks tag the full year as the fourth quarter (ORCL, LHX, AZZ)."""
        return _is_quarter(row.start, row.end) and any(
            abs((end - row.end).days) <= PERIOD_SLACK_DAYS
            for end in self._longer.get(row.value, ())
        )

    def value(self, end: date) -> Decimal | None:
        """The tag's own quarter before one that subtracts two different tags."""
        sized = [self._tags[rank].value(end) for rank in self._sized]
        known = [item for item in sized if item is not None]
        if known:
            # A revenue tag can be a part (contract revenue) of the total.
            return max(known)
        for series in self._tags:
            value = series.value(end)
            if value is not None:
                return value
        return self._merged.value(end)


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
            if abs((known - day).days) <= PERIOD_SLACK_DAYS:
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
            "capex": _Line(facts, CAPEX_CONCEPTS, since=since),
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
                capex = values["capex"]
                out.append(
                    MetricQuarter(
                        cik=self._cik,
                        period_end=end,
                        filed_at=filed,
                        **{**values, "capex": None if capex is None else abs(capex)},
                    )
                )
        return out
