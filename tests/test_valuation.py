from datetime import date, timedelta

import pytest

from analytics.valuation import (
    Fundamental,
    enterprise_value,
    ev_to_ebitda,
    multiple_gaps,
    percentile_rank,
    snapshot,
)


def test_ev_and_multiple_skip_non_positive_ebitda() -> None:
    assert enterprise_value(10.0, 100.0, 50.0) == 1050.0
    assert ev_to_ebitda(1050.0, 50.0) == pytest.approx(21.0)
    assert ev_to_ebitda(1050.0, 0.0) is None
    assert ev_to_ebitda(-10.0, 50.0) is None


def test_percentile_rank_is_share_at_or_below() -> None:
    sample = [10.0, 20.0, 30.0, 40.0]
    assert percentile_rank(sample, 10.0) == 25.0
    assert percentile_rank(sample, 25.0) == 50.0
    assert percentile_rank(sample, 40.0) == 100.0


def test_snapshot_marks_comparable_and_decomposes_growth_times_rerate() -> None:
    start = date(2024, 1, 1)
    closes = [(start + timedelta(days=i), 10.0 + i * 0.01) for i in range(300)]
    funds = [
        Fundamental(as_of=start, ebitda=100.0, net_debt=0.0, shares=10.0),
        Fundamental(as_of=start + timedelta(days=200), ebitda=120.0, net_debt=0.0, shares=10.0),
    ]
    row = snapshot(closes, funds, min_obs=252, year_days=365)
    assert row is not None
    assert row.comparable is True
    assert row.sample_size == 300
    assert row.pctile_5y is not None
    assert row.ebitda_growth_1y is None
    later = snapshot(closes, funds, min_obs=252, year_days=150)
    assert later is not None
    assert later.ebitda_growth_1y == pytest.approx(0.2)
    assert later.multiple_change_1y is not None


def test_short_history_is_not_comparable() -> None:
    start = date(2025, 1, 1)
    closes = [(start + timedelta(days=i), 20.0) for i in range(40)]
    funds = [Fundamental(as_of=start, ebitda=50.0, net_debt=0.0, shares=5.0)]
    row = snapshot(closes, funds, min_obs=252)
    assert row is not None
    assert row.comparable is False
    assert row.pctile_5y is None
    assert row.ev_ebitda == pytest.approx(2.0)


def test_job_fundamentals_put_pre_split_rows_on_the_close_basis() -> None:
    from types import SimpleNamespace

    from analytics.splits import ShareBasis
    from jobs.compute_valuation import fundamentals

    def row(day: date, shares: float, ebitda: float = 100.0) -> SimpleNamespace:
        return SimpleNamespace(as_of=day, shares=shares, ebitda=ebitda, net_debt=0.0)

    metrics = [
        row(date(2025, 6, 30), 200.0),
        # A loss carries no multiple, but its share count still places the split.
        row(date(2025, 9, 30), 201.0, ebitda=-5.0),
        row(date(2025, 12, 31), 1005.0),
    ]
    funds = fundamentals(metrics, ShareBasis([(date(2025, 12, 18), 5)]))
    assert [(item.as_of, item.shares) for item in funds] == [
        (date(2025, 6, 30), 1000.0),
        (date(2025, 9, 30), 0.0),
        (date(2025, 12, 31), 1005.0),
    ]


def test_years_of_losses_have_no_multiple_instead_of_the_last_profit() -> None:
    from types import SimpleNamespace

    from analytics.splits import ShareBasis
    from jobs.compute_valuation import fundamentals

    def row(day: date, ebitda: float) -> SimpleNamespace:
        return SimpleNamespace(as_of=day, shares=10.0, ebitda=ebitda, net_debt=0.0)

    start = date(2022, 1, 1)
    closes = [(start + timedelta(days=i), 10.0) for i in range(1000)]
    back = date(2024, 3, 31)
    metrics = [row(date(2019, 12, 31), 50.0), row(date(2020, 3, 31), -5.0), row(back, 40.0)]
    point = snapshot(closes, fundamentals(metrics, ShareBasis([])))
    assert point is not None
    assert point.sample_size == sum(day >= back for day, _ in closes)
    assert point.comparable is False


def test_a_missing_figure_uses_the_last_complete_quarter_for_a_while() -> None:
    from types import SimpleNamespace

    from analytics.splits import ShareBasis
    from jobs.compute_valuation import fundamentals

    def row(day: date, ebitda: float | None) -> SimpleNamespace:
        return SimpleNamespace(as_of=day, shares=10.0, ebitda=ebitda, net_debt=0.0)

    start, back = date(2022, 1, 1), date(2024, 3, 31)
    closes = [(start + timedelta(days=i), 10.0) for i in range(1000)]
    metrics = [row(start, 50.0), row(date(2022, 3, 31), None), row(back, 40.0)]
    point = snapshot(closes, fundamentals(metrics, ShareBasis([])))
    assert point is not None
    assert point.sample_size == 401 + sum(day >= back for day, _ in closes)


def test_growth_needs_a_multiple_a_year_ago_not_an_older_one() -> None:
    start = date(2022, 1, 1)
    closes = [(start + timedelta(days=i), 10.0) for i in range(1000)]

    def growth(loss_from: date) -> float | None:
        funds = [
            Fundamental(date(2022, 12, 31), ebitda=50.0, net_debt=0.0, shares=10.0),
            Fundamental(loss_from, ebitda=0.0, net_debt=0.0, shares=0.0),
            Fundamental(date(2024, 3, 31), ebitda=40.0, net_debt=0.0, shares=10.0),
        ]
        point = snapshot(closes, funds)
        assert point is not None
        return point.ebitda_growth_1y

    # The last close is 2024-09-26.
    assert growth(date(2023, 12, 31)) == pytest.approx(-0.2)
    assert growth(date(2023, 3, 31)) is None


def test_a_newest_quarter_that_cannot_carry_the_multiple_has_none() -> None:
    from types import SimpleNamespace

    def gaps(**values: float | None) -> list[str]:
        base = {"ebitda": 10.0, "net_debt": 0.0, "shares": 5.0}
        return multiple_gaps(SimpleNamespace(**{**base, **values}))

    assert gaps() == []
    assert gaps(ebitda=-1.0) == ["EBITDA at or below zero"]
    assert gaps(net_debt=None, shares=None) == ["no net debt", "no share count"]


def test_a_last_close_without_a_multiple_is_not_replaced_by_an_older_day() -> None:
    start = date(2026, 1, 1)
    funds = [Fundamental(as_of=start, ebitda=10.0, net_debt=-50.0, shares=10.0)]
    closes = [(start, 9.0), (start + timedelta(days=1), 4.0)]  # EV 40, then -10
    assert snapshot(closes[:1], funds) is not None
    assert snapshot(closes, funds) is None
