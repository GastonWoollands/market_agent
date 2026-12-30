from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from ingest.sec.quarters import HISTORY_YEARS, QuarterHistory
from store.canonical import MetricQuarter
from store.catalog import CatalogInstrument
from store.engine import engine
from store.models import MetricQuarter as QuarterRow
from store.repos import (
    quarter_chain,
    quarters_known_on,
    replace_metric_quarters,
    upsert_instrument,
)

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
    # The next year's 10-Qs repeat each quarter without the unit, then the nine months.
    refiled = [
        *rows,
        _row("2025-01-01", "2025-03-31", 70, "2026-05-01"),
        _row("2025-04-01", "2025-06-30", 80, "2026-08-01"),
        _row("2025-07-01", "2025-09-30", 90, "2026-11-01"),
        _row("2025-01-01", "2025-09-30", 240, "2026-11-01"),
    ]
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


def _last(items: list[MetricQuarter], end: str) -> MetricQuarter:
    return [item for item in items if str(item.period_end) == end][-1]


def test_recast_year_does_not_overwrite_a_known_fourth_quarter() -> None:
    """PPG: the nine months were refiled unchanged, then the next 10-K recast the year."""
    rows = [
        *_year(),
        _row("2025-01-01", "2025-09-30", 330, "2026-11-01"),
        _row("2025-01-01", "2025-12-31", 400, "2027-02-20", "10-K"),
    ]
    assert _last(_versions(Revenues=rows), "2025-12-31").revenue == 170


def test_quarter_is_known_when_both_filings_were_on_the_new_basis() -> None:
    """BTSG: the 9M filing had already restated the year before."""
    rows = [
        _row("2024-01-01", "2024-09-30", 320, "2024-11-01"),
        _row("2024-01-01", "2024-12-31", 440, "2025-02-20", "10-K"),
        _row("2025-01-01", "2025-09-30", 330, "2025-11-01"),
        _row("2024-01-01", "2024-09-30", 220, "2025-11-01"),
        _row("2025-01-01", "2025-12-31", 450, "2026-02-20", "10-K"),
        _row("2024-01-01", "2024-12-31", 300, "2026-02-20", "10-K"),
    ]
    item = _last(_versions(Revenues=rows), "2025-12-31")
    assert (item.revenue, item.filed_at) == (120, date(2026, 2, 20))


def test_restatement_under_one_of_two_equal_tags_is_seen() -> None:
    """DLTR: two tags carried the same revenue and only one was restated."""
    old = _row("2025-01-01", "2025-03-31", 100, "2025-05-01")
    items = _versions(
        Revenues=[old],
        **{CONTRACT: [old, _row("2025-01-01", "2025-03-31", 60, "2026-05-01")]},
    )
    assert [item.revenue for item in items] == [100, 60]


def test_a_refiled_part_does_not_replace_the_total() -> None:
    part = [_row("2025-01-01", "2025-03-31", 80, filed) for filed in ("2025-05-01", "2026-05-01")]
    total = [
        _row("2025-01-01", "2025-03-31", 100, "2025-05-01"),
        _row("2026-01-01", "2026-03-31", 130, "2026-05-01"),
    ]
    items = _versions(Revenues=total, **{CONTRACT: part})
    assert _last(items, "2025-03-31").revenue == 100


def test_first_three_months_filed_after_the_half_year() -> None:
    cfo = [
        _row("2025-01-01", "2025-06-30", 25, "2025-08-01"),
        _row("2025-01-01", "2025-03-31", 10, "2026-05-01"),
        _row("2025-01-01", "2025-06-30", 25, "2026-08-01"),
    ]
    item = _last(_versions(Revenues=_year(), **{CFO: cfo}), "2025-06-30")
    # Not in May: the half year was not yet confirmed next to that comparative (RJET).
    assert (item.cfo, item.filed_at) == (15, date(2026, 8, 1))


def test_negative_capex_difference_is_not_stored_as_spending() -> None:
    capex = [
        _row("2025-01-01", "2025-09-30", 227, "2025-11-01"),
        _row("2025-01-01", "2025-12-31", 49, "2026-02-20", "10-K"),
    ]
    items = _versions(Revenues=_year(), PaymentsToAcquirePropertyPlantAndEquipment=capex)
    assert _last(items, "2025-12-31").capex is None


def test_half_year_mistagged_with_the_quarter_value_does_not_erase_it() -> None:
    rows = [
        _row("2025-01-01", "2025-03-31", 100, "2025-05-01"),
        _row("2025-01-01", "2025-06-30", 210, "2025-08-01"),
        _row("2025-01-01", "2025-06-30", 100, "2026-08-01"),
    ]
    assert _last(_versions(Revenues=rows), "2025-06-30").revenue == 110


def test_two_values_in_one_filing_keep_the_total() -> None:
    pair = [_row("2025-01-01", "2025-03-31", val, "2025-05-01") for val in (100, 48)]
    assert _versions(Revenues=pair)[0].revenue == 100
    assert _versions(Revenues=pair[::-1])[0].revenue == 100
    drifted = [pair[0], _row("2025-01-02", "2025-03-31", 48, "2025-05-01")]
    assert _versions(Revenues=drifted)[0].revenue == 100


def test_zero_revenue_placeholder_does_not_hide_the_real_tag() -> None:
    items = _versions(
        Revenues=[_row("2025-01-01", "2025-03-31", 0, "2025-05-01")],
        RevenueFromContractWithCustomerIncludingAssessedTax=_year()[:1],
    )
    assert [item.revenue for item in items] == [100]


def test_one_recast_does_not_mark_every_later_year() -> None:
    """TTD: a cash-flow change in 2024's half year must not hide the half years after it."""

    def year(y: int, quarter: int, half: int) -> list[dict[str, object]]:
        rows = []
        for filed in (y, y + 1):
            rows.append(_row(f"{y}-01-01", f"{y}-03-31", quarter, f"{filed}-05-01"))
            rows.append(_row(f"{y}-01-01", f"{y}-06-30", half, f"{filed}-08-01"))
        return rows

    revenue = [_row(f"{y}-04-01", f"{y}-06-30", 100, f"{y}-08-01") for y in (2023, 2024, 2025)]
    cfo = [*year(2023, 10, 25), *year(2024, 12, 30), *year(2025, 14, 35)]
    cfo = [row for row in cfo if row["filed"] <= "2026-12-29"]
    changed = next(r for r in cfo if r["val"] == 25 and r["filed"] == "2024-08-01")
    changed["val"] = 45
    items = _versions(Revenues=revenue, **{CFO: cfo})
    assert _last(items, "2024-06-30").cfo == 18  # once both spans are filed again
    assert [i.cfo for i in items if str(i.period_end) == "2025-06-30"] == [21]


CAPEX = "PaymentsToAcquirePropertyPlantAndEquipment"
OTHER_CAPEX = "PaymentsToAcquireProductiveAssets"
GROSS_OF_TAX = "RevenueFromContractWithCustomerIncludingAssessedTax"


def _spans(values: list[int], *, first: str = "2025-05-01") -> list[dict[str, object]]:
    """Year-to-date spans of calendar 2025, filed as a normal year."""
    ends = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"]
    filed = [first, "2025-08-01", "2025-11-01", "2026-02-20"]
    forms = ["10-Q", "10-Q", "10-Q", "10-K"]
    return [
        _row("2025-01-01", end, val, day, form)
        for end, val, day, form in zip(ends, values, filed, forms, strict=False)
    ]


def test_two_tags_that_disagree_are_never_subtracted() -> None:
    """ETR: nine months of a small tag, the full year of another."""
    small, year = _spans([30, 70, 106]), _spans([0, 0, 0, 5065])[3:]
    prior = [_row("2024-01-01", "2024-12-31", 4000, "2025-02-20", "10-K")]
    prior_small = [_row("2024-01-01", "2024-12-31", 90, "2025-02-20", "10-K")]
    items = _versions(Revenues=_year(), **{CAPEX: prior_small + small, OTHER_CAPEX: prior + year})
    assert [item.capex for item in items] == [30, 40, 36, None]


def test_two_tags_that_agree_bridge_a_switch_in_the_10k() -> None:
    prior = _row("2024-01-01", "2024-12-31", 90, "2025-02-20", "10-K")
    again = {**prior, "filed": "2026-02-20"}
    items = _versions(
        Revenues=_year(),
        **{
            CAPEX: [prior, *_spans([30, 70, 106])],
            OTHER_CAPEX: [again, *_spans([0] * 3 + [150])[3:]],
        },
    )
    assert _last(items, "2025-12-31").capex == 44


def test_gross_of_tax_total_beats_a_fraction_of_revenue() -> None:
    """CPS tags 22M as Revenues next to a total of 723M."""
    items = _versions(
        Revenues=[_row("2025-01-01", "2025-03-31", 22, "2025-05-01")],
        **{GROSS_OF_TAX: [_row("2025-01-01", "2025-03-31", 723, "2025-05-01")]},
    )
    assert items[0].revenue == 723


def test_mis_scaled_tag_does_not_supply_the_fourth_quarter() -> None:
    """PLXS tags one revenue line in millions until the 10-K."""
    items = _versions(
        **{CONTRACT: _spans([1, 2, 3, 4000]), GROSS_OF_TAX: _spans([1000, 2000, 3000, 4000])}
    )
    assert [item.revenue for item in items] == [1000] * 4


def test_one_revenue_definition_for_the_whole_year() -> None:
    """EQT: hedges make total revenue smaller than contract revenue in some quarters."""
    contract, total = _spans([100, 220, 360, 480]), _spans([60, 150, 230, 400])
    items = _versions(Revenues=total, **{CONTRACT: contract})
    assert [item.revenue for item in items] == [100, 120, 140, 120]


def test_dropped_tag_moves_the_whole_year_or_nothing() -> None:
    """MA: the next 10-K repeats the year only under net revenue."""
    gross, net = _spans([100, 210, 330, 460]), _spans([70, 150, 230, 320])
    later = _row("2025-01-01", "2025-12-31", 320, "2027-02-20", "10-K")
    both = _versions(Revenues=[*net, later], **{CONTRACT: gross})
    assert sum(_last(both, str(end)).revenue for end in {i.period_end for i in both}) == 320
    alone = _versions(Revenues=[later], **{CONTRACT: gross})
    assert _last(alone, "2025-12-31").revenue == 130


def test_two_month_stub_is_not_a_quarter() -> None:
    """FERG: five months to the new year end minus the old first quarter."""
    rows = [
        _row("2025-08-01", "2025-10-31", 90, "2025-12-01"),
        _row("2025-08-01", "2025-12-31", 140, "2026-02-20", "10-K"),
    ]
    assert [str(item.period_end) for item in _versions(Revenues=rows)] == ["2025-10-31"]


def test_amount_moved_between_quarters_updates_both() -> None:
    cfo = [
        *_spans([10, 25]),
        _row("2025-01-01", "2025-03-31", 15, "2026-05-01"),
        _row("2025-01-01", "2025-06-30", 25, "2026-08-01"),
    ]
    item = _last(_versions(Revenues=_year(), **{CFO: cfo}), "2025-06-30")
    assert (item.cfo, item.filed_at) == (10, date(2026, 8, 1))


def test_two_unrelated_restatements_do_not_make_a_quarter() -> None:
    """GVA corrected nine months one year and recast the full year the next."""
    rows = [
        *_spans([800, 1600, 2497, 3445]),
        _row("2025-01-01", "2025-09-30", 2560, "2026-02-20", "10-K"),
        _row("2025-01-01", "2025-12-31", 2914, "2027-02-22", "10-K"),
    ]
    assert _last(_versions(Revenues=rows), "2025-12-31").revenue == 885


def test_recast_is_noticed_when_the_10k_also_changes_tag() -> None:
    old = [_row("2024-01-01", "2024-12-31", 440, "2025-02-20", "10-K"), *_spans([100, 210, 330])]
    new = [
        _row("2025-01-01", "2025-12-31", 350, "2026-02-20", "10-K"),
        _row("2024-01-01", "2024-12-31", 300, "2026-02-20", "10-K"),
    ]
    ends = {str(i.period_end) for i in _versions(Revenues=old, **{CONTRACT: new})}
    assert "2025-12-31" not in ends


def test_a_quarter_without_capex_is_zero_not_unknown() -> None:
    items = _versions(Revenues=_year(), **{CAPEX: _spans([10, 10])})
    assert _last(items, "2025-06-30").capex == 0


def test_second_filing_of_the_day_wins_over_the_larger_number() -> None:
    first = {**_row("2025-01-01", "2025-03-31", 67, "2025-05-01"), "accn": "0001-25-000001"}
    second = {**first, "val": 65, "accn": "0001-25-000002"}
    items = _versions(Revenues=[first, second])
    assert [item.revenue for item in items] == [65]


def test_quarter_equal_to_the_half_year_is_kept() -> None:
    ebit = [
        _row("2025-04-01", "2025-06-30", 7, "2025-08-01"),
        _row("2025-01-01", "2025-06-30", 7, "2025-08-01"),
    ]
    assert _last(_versions(Revenues=_year(), OperatingIncomeLoss=ebit), "2025-06-30").ebit == 7


def test_first_date_does_not_depend_on_where_the_window_starts() -> None:
    """KO: the oldest quarter needs the year before it to notice a recast."""
    rows = _year()
    facts = {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": rows}}}}}
    late = QuarterHistory(facts, today=date(2025 + HISTORY_YEARS, 12, 20)).versions()
    assert _seen(late) == [("2025-12-31", "2026-02-20", 170)]


def _refiled(values: list[int | None]) -> list[dict[str, object]]:
    """The same spans as comparatives in the filings of 2026 and the 10-K of early 2027."""
    ends = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"]
    filed = ["2026-05-01", "2026-08-01", "2026-11-01", "2027-02-20"]
    return [
        _row("2025-01-01", end, val, day)
        for end, val, day in zip(ends, values, filed, strict=False)
        if val is not None
    ]


def _latest(items: list[MetricQuarter], name: str) -> list[int | None]:
    values = {item.period_end: getattr(item, name) for item in items}
    return [values[end] for end in sorted(values)]


def test_a_single_quarter_does_not_flip_the_year_to_another_tag() -> None:
    """DVN: total revenue is larger in the year, contract revenue in the first quarter."""
    contract, total = [110, 200, 300, 390], [100, 210, 320, 430]
    items = _versions(
        Revenues=[*_spans(total), *_refiled(total)],
        **{CONTRACT: [*_spans(contract), *_refiled(contract)]},
    )
    assert _latest(items, "revenue") == [100, 110, 110, 110]
    assert max(item.filed_at for item in items) == date(2026, 2, 20)


def test_fourth_quarter_is_not_revised_without_the_third() -> None:
    """GEO restated nine months only; HON recast them again after the 10-K."""
    cfo = [*_spans([80, 172, 312, 296]), *_refiled([80, 172, 228, 296])]
    assert _latest(_versions(Revenues=_year(), **{CFO: cfo}), "cfo") == [80, 92, 140, -16]


def test_unit_sold_mid_year_revises_the_quarters_after_it() -> None:
    """DOV: first half never restated, third quarter and year without the unit."""
    rows = [*_spans([20, 41, 63, 84]), *_refiled([20, 41, 58, 77])]
    third = _row("2025-07-01", "2025-09-30", 20, "2026-11-01")
    assert _latest(_versions(Revenues=[*rows, third]), "revenue") == [20, 21, 20, 19]


def test_second_recast_after_the_10k_leaves_the_fourth_quarter_unknown() -> None:
    """HON: the year is on one basis, nine months were recast again eight months later."""
    prior = [
        _row("2024-01-01", "2024-12-31", 440, "2025-02-20", "10-K"),
        _row("2024-01-01", "2024-12-31", 300, "2026-02-20", "10-K"),
    ]
    rows = [*prior, *_spans([23, 47, 70, 81]), *_refiled([20, 41, 26])]
    third = _row("2025-07-01", "2025-09-30", 9, "2026-11-01")
    item = _last(_versions(Revenues=_year(), **{CFO: [*rows, third]}), "2025-12-31")
    assert item.cfo is None


def test_full_restatement_revises_every_quarter() -> None:
    cfo = [*_spans([10, 25, 45, 70]), *_refiled([8, 20, 36, 56])]
    assert _latest(_versions(Revenues=_year(), **{CFO: cfo}), "cfo") == [8, 12, 16, 20]


def test_mistagged_comparatives_are_ignored() -> None:
    """FIX tagged a quarter as the year; PVH flipped a sign; XRAY tagged zeros."""
    good = _spans([209, 500, 888, 1315])
    year_is_quarter = [
        _row("2025-01-01", "2025-03-31", 209, "2026-05-01"),
        _row("2025-01-01", "2025-12-31", 209, "2026-05-01"),
    ]
    flipped = _refiled([-209, -500, -888])
    zeros = [_row("2025-04-01", "2025-06-30", 0, "2026-08-01")]
    for bad in (year_is_quarter, flipped, zeros):
        items = _versions(Revenues=_year(), **{CFO: [*good, *bad, *_refiled([209, 500, 888])]})
        assert _latest(items, "cfo") == [209, 291, 388, 427]


def test_total_moving_to_another_tag_keeps_the_known_revenue() -> None:
    """IREN: the contract tag held the total, a year later only a small part of it."""
    contract = [
        _row("2025-07-01", "2025-09-30", 240, "2025-11-05"),
        _row("2025-07-01", "2025-12-31", 500, "2026-02-05"),
        _row("2025-07-01", "2025-09-30", 7, "2026-11-05"),
    ]
    total = [_row("2025-07-01", "2025-09-30", 240, "2026-11-05")]
    items = _versions(Revenues=total, **{CONTRACT: contract})
    assert _last(items, "2025-09-30").revenue == 240


def test_revenue_tag_left_behind_moves_the_year_even_to_a_smaller_number() -> None:
    """PM stopped reporting revenue with excise tax after the first quarter."""
    gross = _spans([193])
    items = _versions(Revenues=_spans([80, 170, 261, 352]), **{CONTRACT: gross})
    assert _latest(items, "revenue") == [80, 90, 91, 91]


def test_a_small_part_never_takes_over_a_settled_year() -> None:
    """MTDR: the next 10-Q repeats only the smaller capex tag."""
    part = [*_spans([8, 12, 26, 34]), *_refiled([8, 12])]
    oil = "PaymentsToAcquireOilAndGasProperty"
    items = _versions(Revenues=_year(), **{OTHER_CAPEX: _spans([55, 104, 168, 215]), oil: part})
    assert _latest(items, "capex") == [55, 49, 64, 47]


def test_a_value_that_returns_is_not_a_recast() -> None:
    """CHD: the prior year read as a pro forma for a few months."""
    rows = [
        _row("2024-01-01", "2024-12-31", 440, "2025-02-20", "10-K"),
        _row("2024-01-01", "2024-12-31", 18, "2025-05-01"),
        *_year(),
        _row("2024-01-01", "2024-12-31", 440, "2026-02-20", "10-K"),
    ]
    assert _last(_versions(Revenues=rows), "2025-12-31").filed_at == date(2026, 2, 20)


def test_entry_without_a_cik_has_no_quarters() -> None:
    facts = {"us-gaap": {"Revenues": {"units": {"USD": _year()}}}}
    assert QuarterHistory({"facts": facts}, today=TODAY).versions() == []


def test_chain_follows_the_newest_fiscal_calendar() -> None:
    """FERG moved its year end from July to December and refiled the past."""
    ends = [
        date(2025, 1, 31), date(2025, 3, 31), date(2025, 4, 30), date(2025, 6, 30),
        date(2025, 7, 31), date(2025, 9, 30), date(2025, 10, 31), date(2025, 12, 31),
    ]  # fmt: skip
    rows = [QuarterRow(period_end=end) for end in ends]
    months = [row.period_end.month for row in quarter_chain(rows)]
    assert months == [3, 6, 9, 12]
    # Before the change only the old calendar was known.
    old = [row for row in rows if row.period_end.month in (1, 4, 7, 10)]
    assert quarter_chain(old) == old
    assert quarter_chain([]) == []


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
