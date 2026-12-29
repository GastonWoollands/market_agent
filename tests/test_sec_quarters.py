from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from ingest.sec.quarters import QuarterHistory
from store.canonical import MetricQuarter
from store.catalog import CatalogInstrument
from store.engine import engine
from store.repos import quarters_known_on, replace_metric_quarters, upsert_instrument

TODAY = date(2026, 12, 29)
CONTRACT = "RevenueFromContractWithCustomerExcludingAssessedTax"
CFO = "NetCashProvidedByUsedInOperatingActivities"


def _row(start: str, end: str, val: int, filed: str, form: str = "10-Q") -> dict[str, object]:
    return {"start": start, "end": end, "val": val, "filed": filed, "form": form}


def _versions(**concepts: list[dict[str, object]]) -> list[MetricQuarter]:
    facts = {"us-gaap": {name: {"units": {"USD": rows}} for name, rows in concepts.items()}}
    return QuarterHistory({"cik": 1, "facts": facts}, today=TODAY).versions()


def _year(annual: int = 500) -> list[dict[str, object]]:
    """Calendar 2025: 100, 110, 120 reported; the 10-K gives only the full year."""
    return [
        _row("2025-01-01", "2025-03-31", 100, "2025-05-01"),
        _row("2025-04-01", "2025-06-30", 110, "2025-08-01"),
        _row("2025-07-01", "2025-09-30", 120, "2025-11-01"),
        _row("2025-01-01", "2025-09-30", 330, "2025-11-01"),
        _row("2025-01-01", "2025-12-31", annual, "2026-02-20", "10-K"),
    ]


def _seen(items: list[MetricQuarter]) -> list[tuple[str, str, int]]:
    return [(str(i.period_end), str(i.filed_at), int(i.revenue)) for i in items]


def test_each_quarter_is_dated_by_the_filing_that_made_it_known() -> None:
    assert _seen(_versions(Revenues=_year())) == [
        ("2025-03-31", "2025-05-01", 100),
        ("2025-06-30", "2025-08-01", 110),
        ("2025-09-30", "2025-11-01", 120),
        ("2025-12-31", "2026-02-20", 170),
    ]


def test_cash_flow_quarters_come_from_year_to_date_spans() -> None:
    items = _versions(
        Revenues=_year(),
        **{
            CFO: [
                _row("2025-01-01", "2025-03-31", 10, "2025-05-01"),
                _row("2025-01-01", "2025-06-30", 25, "2025-08-01"),
                _row("2025-01-01", "2025-09-30", 20, "2025-11-01"),
                _row("2025-01-01", "2025-12-31", 60, "2026-02-20", "10-K"),
            ]
        },
    )
    assert [item.cfo for item in items] == [10, 15, -5, 40]


def test_a_restatement_adds_a_version_and_keeps_the_first() -> None:
    rows = [*_year(), _row("2025-01-01", "2025-03-31", 90, "2026-05-01")]
    first_quarter = [item for item in _seen(_versions(Revenues=rows)) if item[0] == "2025-03-31"]
    assert first_quarter == [
        ("2025-03-31", "2025-05-01", 100),
        ("2025-03-31", "2026-05-01", 90),
    ]


def test_an_unchanged_comparative_is_not_a_new_version() -> None:
    rows = [*_year(), _row("2025-01-01", "2025-03-31", 100, "2026-05-01")]
    assert len(_versions(Revenues=rows)) == 4


def test_a_difference_is_revised_only_when_both_spans_were_filed_again() -> None:
    cfo = [
        _row("2025-01-01", "2025-03-31", 10, "2025-05-01"),
        _row("2025-01-01", "2025-06-30", 25, "2025-08-01"),
        _row("2025-01-01", "2025-03-31", 4, "2026-05-01"),
        _row("2025-01-01", "2025-06-30", 16, "2026-08-01"),
    ]
    items = _versions(Revenues=_year(), **{CFO: cfo})
    second = [(str(i.filed_at), i.cfo) for i in items if i.period_end == date(2025, 6, 30)]
    # Not 25 - 4 = 21 in May: the six months were still on the old basis.
    assert second == [("2025-08-01", 15), ("2026-08-01", 12)]


def test_fourth_quarter_waits_when_the_10k_recasts_the_business() -> None:
    """A unit sold in Q4 leaves the 10-K's year but not the nine months filed before it."""
    rows = [
        _row("2024-01-01", "2024-12-31", 440, "2025-02-20", "10-K"),
        *_year(annual=350),
        _row("2024-01-01", "2024-12-31", 300, "2026-02-20", "10-K"),
    ]
    assert "2025-12-31" not in [item[0] for item in _seen(_versions(Revenues=rows))]
    refiled = [*rows, _row("2025-01-01", "2025-09-30", 240, "2026-11-01")]
    assert _seen(_versions(Revenues=refiled))[-1] == ("2025-12-31", "2026-11-01", 110)


def test_full_year_tagged_as_the_quarter_is_ignored() -> None:
    """ORCL tags the year as Q4 under another revenue tag; the difference is the quarter."""
    items = _versions(
        **{CONTRACT: _year()},
        Revenues=[_row("2025-10-01", "2025-12-31", 500, "2026-02-20", "10-K")],
    )
    assert _seen(items)[-1] == ("2025-12-31", "2026-02-20", 170)


def test_negative_revenue_never_becomes_a_quarter() -> None:
    assert _seen(_versions(Revenues=_year(annual=200)))[-1][0] == "2025-09-30"
    assert _versions(Revenues=[_row("2025-01-01", "2025-03-31", -5, "2025-05-01")]) == []


def test_total_revenue_wins_over_its_contract_part() -> None:
    part = [_row("2025-01-01", "2025-03-31", 80, "2025-05-01")]
    assert _seen(_versions(Revenues=_year(), **{CONTRACT: part}))[0][2] == 100


def test_period_end_that_drifts_a_few_days_is_one_quarter() -> None:
    rows = [
        _row("2025-01-01", "2025-03-31", 100, "2025-05-01"),
        _row("2024-12-30", "2025-03-29", 100, "2026-05-01"),
    ]
    assert _seen(_versions(Revenues=rows)) == [("2025-03-31", "2025-05-01", 100)]


def test_capex_is_positive_and_missing_lines_stay_empty() -> None:
    capex = [_row("2025-01-01", "2025-03-31", -7, "2025-05-01")]
    item = _versions(Revenues=_year()[:1], PaymentsToAcquirePropertyPlantAndEquipment=capex)[0]
    assert item.capex == 7
    assert item.gross_profit is None and item.ebit is None


def _postgres_up() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1 FROM metric_quarter LIMIT 1"))
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _postgres_up(), reason="postgres not available or not migrated")
def test_known_on_a_day_ignores_later_filings() -> None:
    def version(filed: date, revenue: int) -> MetricQuarter:
        return MetricQuarter(
            cik="1", period_end=date(2025, 3, 31), filed_at=filed, revenue=Decimal(revenue)
        )

    versions = [version(date(2025, 5, 1), 100), version(date(2026, 5, 1), 90)]
    with Session(engine) as session:
        item = CatalogInstrument(ticker="ZZQTR", yahoo="ZZQTR", name="Quarter fixture")
        instrument = upsert_instrument(session, item)
        session.flush()
        replace_metric_quarters(session, instrument.id, versions)
        replace_metric_quarters(session, instrument.id, versions)

        def known(day: date) -> list[int]:
            return [int(row.revenue) for row in quarters_known_on(session, instrument.id, day)]

        before, then, now = (
            known(day) for day in (date(2025, 4, 30), date(2025, 12, 31), date(2026, 12, 1))
        )
        session.rollback()
    assert (before, then, now) == ([], [100], [90])
