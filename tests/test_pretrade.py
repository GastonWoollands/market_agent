"""Pre-trade read: the arithmetic, the three-state flags, the cross-reads and the rows."""

from dataclasses import replace
from datetime import date, timedelta
from math import isclose
from types import SimpleNamespace

import pytest

from analytics.cross_reads import CrossInputs, CrossReads
from analytics.multiples import EarningsMultiple
from analytics.phrasing import ordinal, signed_pct, times, usd
from analytics.relations import (
    BetaSplit,
    CapitalReturn,
    DebtRoom,
    PriceAttribution,
    Statement,
    percentile_in,
)
from analytics.risk_flags import FlagInputs, RiskFlags
from api.peers import PeerInput, build_peers, self_input
from api.pretrade import Context, PreTradeRead, is_company
from api.schemas import TickerCredit, TickerOptions, TickerStreet
from api.ticker import aligned_returns, build_compare, build_ticker
from store.catalog import load_risk_flags
from tests.test_ticker_api import TODAY, _bench, _name, _series, _ttm

RULES = load_risk_flags()
NOW = Statement(
    as_of=date(2026, 9, 30),
    revenue=1200.0,
    ebitda=300.0,
    ebit=200.0,
    cfo=250.0,
    capex=175.0,
    fcf=75.0,
    net_debt=600.0,
    interest=50.0,
    net_income=100.0,
    equity=1000.0,
    shares=10.0,
)
THEN = replace(
    NOW,
    as_of=date(2025, 9, 30),
    revenue=1000.0,
    ebitda=240.0,
    ebit=160.0,
    cfo=200.0,
    capex=80.0,
    fcf=120.0,
    net_debt=400.0,
    equity=900.0,
    shares=12.0,
)


def _flags(**kwargs) -> dict:
    given = {"statement": NOW, "today": TODAY, "price_as_of": TODAY, "member": True}
    given.update(kwargs)
    flags = RiskFlags(RULES.flags, ttm_stale_days=150, price_stale_days=5)
    return {flag.rule: flag for flag in flags.evaluate(FlagInputs(**given))}


def _cross(**kwargs) -> dict:
    return {r.key: r for r in CrossReads(RULES.cross_reads).evaluate(CrossInputs(**kwargs))}


def test_price_attribution_multiplies_back_to_the_price() -> None:
    closes = [(date(2025, 10, 30), 100.0), (date(2026, 10, 30), 130.0)]
    read = PriceAttribution.one_year(closes, [THEN, NOW])
    product = (
        (1 + read.ebitda) * (1 + read.multiple) * (1 + read.equity_share) * (1 + read.per_share)
    )
    assert isclose(product - 1, read.price)
    assert isclose(read.price, 0.30)
    assert isclose(read.ebitda, 0.25)
    more_debt = PriceAttribution.one_year(closes, [THEN, replace(NOW, net_debt=1200.0)])
    assert more_debt.equity_share < read.equity_share
    assert isclose(read.per_share, 12 / 10 - 1)  # fewer shares lift the price


@pytest.mark.parametrize("bad", [{"net_debt": None}, {"ebitda": -5.0}, {"ebitda": 5000.0}])
def test_price_attribution_refuses_gaps_and_base_effects(bad: dict) -> None:
    closes = [(date(2025, 10, 30), 100.0), (date(2026, 10, 30), 130.0)]
    assert PriceAttribution.one_year(closes, [THEN, replace(NOW, **bad)]) is None


def test_capital_return_and_what_new_capital_earned() -> None:
    read = CapitalReturn.of(NOW, THEN)
    assert isclose(read.roic, 200 * 0.79 / 1600)
    assert isclose(read.roic_prior, 160 * 0.79 / 1300)
    assert isclose(read.incremental, 40 * 0.79 / 300)
    assert CapitalReturn.of(replace(NOW, equity=-10.0), THEN) is None
    assert CapitalReturn.of(replace(NOW, equity=1.0, net_debt=1.0), THEN) is None
    assert CapitalReturn.of(replace(NOW, equity=700.0), THEN).incremental is None


def test_debt_room_hits_the_limit_exactly() -> None:
    room = DebtRoom.of(NOW, max_leverage=5.0, min_cover=1.5)
    assert isclose(600 / (300 * (1 - room.ebitda_fall)), 5.0)
    assert isclose(200 * (1 - room.ebit_fall) / 50, 1.5)
    assert DebtRoom.of(replace(NOW, net_debt=-1.0), max_leverage=5, min_cover=1).ebitda_fall is None


def test_beta_split_and_percentile() -> None:
    split = BetaSplit.of(-0.20, -0.05, 2.0)
    assert isclose(split.explained, -0.10) and isclose(split.residual, -0.10)
    assert percentile_in([1.0] * 5, 1.0) is None
    assert percentile_in([*range(1, 10), None, 10], 5) == 50


def test_pe_states() -> None:
    assert EarningsMultiple.of(200.0, 10.0).value == 20.0
    assert EarningsMultiple.of(200.0, -1.0) == EarningsMultiple(None, "loss")
    assert EarningsMultiple.of(200.0, None).status == "unavailable"


def test_phrasing() -> None:
    assert [ordinal(n) for n in (0, 1, 2, 3, 11, 12, 22, 100)] == [
        "0th", "1st", "2nd", "3rd", "11th", "12th", "22nd", "100th",
    ]  # fmt: skip
    assert times(-0.01) == "0.0x"
    assert signed_pct(-0.0001) == "0.0%"
    assert usd(-13_655_000_000) == "-$13.7B"


def test_missing_inputs_are_unknown_never_clear() -> None:
    flags = _flags(statement=None, price_as_of=None, member=False)
    assert flags.pop("stale_price").state == "fired"
    assert {flag.state for flag in flags.values()} == {"unknown"}
    gap = _flags(statement=replace(NOW, net_debt=None), last_leverage=(7.6, date(2026, 3, 31)))[
        "leverage"
    ]
    assert gap.state == "unknown" and "7.6x EBITDA on 2026-03-31" in gap.detail


def test_debt_without_ebitda_is_the_worst_leverage() -> None:
    assert _flags(statement=replace(NOW, ebitda=-10.0))["leverage"].severity == "red"
    assert _flags(statement=replace(NOW, ebitda=-10.0, net_debt=-5.0))["leverage"].state == "clear"


@pytest.mark.parametrize(
    ("rule", "inputs", "severity"),
    [
        ("leverage", {"statement": replace(NOW, net_debt=900.0)}, "amber"),
        ("leverage", {"statement": replace(NOW, net_debt=1500.0)}, "red"),
        ("interest_cover", {"interest_cover": 3.0}, "amber"),
        ("interest_cover", {"interest_cover": -0.1}, "red"),
        ("dilution", {"share_change": 0.03}, "amber"),
        ("dilution", {"share_change": 0.10}, "red"),
        ("cash_burn", {"statement": replace(NOW, fcf=-1.0), "financing_gap": 0.01}, "amber"),
        ("cash_burn", {"statement": replace(NOW, fcf=-1.0), "financing_gap": 0.40}, "red"),
        ("implied_credit", {"implied_bucket": "B"}, "amber"),
        ("implied_credit", {"implied_bucket": "CCC"}, "red"),
        ("short_interest", {"short_share": 0.2}, "red"),
        ("earnings_near", {"earnings": TODAY, "earnings_sessions": 10}, "amber"),
        ("stale_ttm", {"statement": replace(NOW, as_of=TODAY - timedelta(days=151))}, "amber"),
        ("stale_price", {"price_as_of": TODAY - timedelta(days=6)}, "red"),
        ("accrual", {"fiscal_cfo": 5.0, "fiscal_income": 9.0}, "amber"),
        ("score_exclusion", {"exclusions": ("Base effect",)}, "amber"),
    ],
)
def test_flag_fires_at_its_level(rule: str, inputs: dict, severity: str) -> None:
    flag = _flags(**inputs)[rule]
    assert (flag.state, flag.severity) == ("fired", severity)


def test_bank_has_no_debt_or_cash_flow_rules() -> None:
    rules = set(_flags(bank=True))
    assert not rules & {"leverage", "interest_cover", "cash_burn", "accrual", "implied_credit"}


def test_growth_vs_cash_absorbs_the_capex_gap() -> None:
    reads = _cross(now=NOW, then=THEN, ebitda_growth=0.25)
    assert "income_vs_cash" not in reads  # 75 / 100 is above the level
    low = replace(NOW, fcf=50.0, capex=200.0)
    reads = _cross(now=low, then=THEN, ebitda_growth=0.25)
    assert "80% of CFO, from 40%" in reads["growth_vs_cash"].detail
    assert "income_vs_cash" not in reads  # same story, told once
    reads = _cross(now=replace(low, cfo=90.0), then=THEN, ebitda_growth=0.25)
    assert "CFO is below net income" in reads["income_vs_cash"].question


def test_cross_reads_need_disagreement() -> None:
    assert _cross() == {}
    assert "price_vs_estimates" in _cross(ret_3m=-0.2, eps_change_90d=0.03)
    assert "price_vs_estimates" not in _cross(ret_3m=-0.2, eps_change_90d=-0.03)
    assert "cheap_and_shrinking" in _cross(own_pctile=10, ebitda_growth=-0.1)
    assert "rich_and_slow" in _cross(own_pctile=80, ebitda_growth=0.01)
    assert "premium_vs_growth" in _cross(sector_multiple_pctile=90, sector_growth_pctile=40)
    assert "discount_vs_growth" in _cross(sector_multiple_pctile=40, sector_growth_pctile=90)
    assert "own_vs_sector" in _cross(own_pctile=10, sector_multiple_pctile=90, ev_ebitda=20.0)
    rated = {"implied_bucket": "A", "agency_bucket": "AA"}
    assert "market_vs_agency" in _cross(**rated, implied_position="within")
    assert "market_vs_agency" not in _cross(**rated, implied_position="above")


def test_ebitda_break_replaces_the_multiple_reads() -> None:
    reads = _cross(
        now=replace(NOW, ebitda=10.0), then=THEN, ebitda_growth=-0.96, own_pctile=96,
        sector_multiple_pctile=99, sector_growth_pctile=1, ev_ebitda=90.0,
    )  # fmt: skip
    assert "ebitda_swing" in reads
    assert not set(reads) & {"rich_and_slow", "premium_vs_growth", "own_vs_sector"}


def test_relative_returns_end_on_the_last_shared_day() -> None:
    bench = _series(300, step=0.001)
    own = _series(300)[:-40]
    left, right = aligned_returns(own, bench)
    expected = bench[-41][1] / bench[-41 - 63][1] - 1
    assert isclose(right["3m"], expected)
    assert isclose(left["3m"], own[-1][1] / own[-64][1] - 1)
    assert aligned_returns(own, []) == ({}, {})


def _read(item, *, sector=(), **blocks):
    bench = _bench()
    page = build_ticker(item, bench, today=TODAY)
    for key, value in blocks.items():
        setattr(page, key, value)
    me = self_input(page)
    page.peers = build_peers(me, sector) if sector else None
    context = Context(today=TODAY, rules=RULES, treasury=0.045, treasury_as_of=TODAY)
    return page, PreTradeRead(item, page, sector=sector, context=context, bench=bench).response()


def _company(**kwargs):
    row = {"net_income": 90.0, "equity": 500.0}
    ttm = [
        _ttm(date(2025, 6, 30), revenue=800.0, ebitda=160.0, **row),
        _ttm(date(2026, 6, 30), **row),
    ]
    return _name(ttm=ttm, closes=_series(420), **kwargs)


def test_seven_rows_in_order_with_dates_and_no_verdict() -> None:
    sector = [
        PeerInput(f"P{n}", None, "Industrials", 1e3, 8.0 + n, 50.0, 0.04, 1.0, 0.01 * n, pe=15.0)
        for n in range(12)
    ]
    page, read = _read(_company(), sector=sector)
    assert [row.key for row in read.rows] == [
        "valuation", "cash", "balance", "trend", "expectations", "positioning", "event",
    ]  # fmt: skip
    rows = {row.key: row for row in read.rows}
    assert rows["valuation"].as_of == page.price.as_of
    assert rows["cash"].as_of == date(2026, 6, 30)
    text = " ".join(rows["valuation"].relations)
    assert "= EBITDA +25.0% x multiple" in text
    assert "what you pay vs what you get" in text
    assert "vs 10y Treasury 4.5%" in text
    pe = next(m for m in rows["valuation"].metrics if m.label.startswith("P/E TTM"))
    assert pe.compare == "sector 15.0x"
    assert rows["expectations"].unavailable and rows["event"].unavailable


def test_old_stored_multiple_is_called_out() -> None:
    value = SimpleNamespace(
        as_of=TODAY, ev=1500.0, ebitda=160.0, ev_ebitda=9.4, pctile_5y=40.0,
        comparable=True, sample_size=1200, ebitda_growth_1y=0.1,
    )  # fmt: skip
    _page, read = _read(_company(valuation=value))
    assert "before the 2026-06-30 quarter was stored" in " ".join(read.rows[0].relations)
    item = _company(valuation=value)
    item.ttm[-1].net_debt = None
    _page, read = _read(item)
    text = " ".join(read.rows[0].relations)
    assert "rest on the 2025-06-30 quarter" in text
    assert "the 2026-06-30 quarter has no net debt" in text
    value.pctile_5y = 5.0
    assert "cheap_and_growing" not in {r.key for r in _read(item)[1].cross_reads}
    value.ebitda = 200.0
    _page, read = _read(_company(valuation=value))
    assert "was stored" not in " ".join(read.rows[0].relations)


def test_event_row_builds_the_watch_list_from_stored_rows() -> None:
    event = SimpleNamespace(
        date=TODAY + timedelta(days=4), title="ACME earnings", kind="earnings",
        extra={"eps_estimate": 1.25, "revenue_estimate": None},
    )  # fmt: skip
    _page, read = _read(_company(events=[event]))
    row = read.rows[-1]
    values = {metric.label: metric.value for metric in row.metrics}
    assert values["Consensus EPS"] == "1.25"
    assert "consensus revenue" in row.unavailable
    assert next(f for f in read.flags if f.rule == "earnings_near").state == "fired"


def test_event_falls_back_to_the_options_date_and_old_quotes_are_dated() -> None:
    options = TickerOptions(
        as_of=TODAY - timedelta(days=20), spot=100.0, atm_iv_30d=0.4,
        earnings_date=TODAY + timedelta(days=60), earnings_estimate=True,
    )  # fmt: skip
    _page, read = _read(_company(), options=options, street=TickerStreet())
    assert read.rows[-1].source == "Yahoo, estimated"
    positioning = " ".join(read.rows[-2].relations)
    assert "one-month move of ±12%" in positioning and "days older than the close" in positioning


def test_bank_rows_use_book_and_skip_ev() -> None:
    ttm = [_ttm(date(2026, 6, 30), net_income=80.0, equity=600.0, source="yahoo")]
    page, read = _read(_name("BANKCO", ttm=ttm, bank=True), credit=TickerCredit(unavailable="bank"))
    labels = [metric.label for metric in read.rows[0].metrics]
    assert labels[:3] == ["P/E TTM, GAAP", "P/B", "ROE"]
    assert "do not apply to a bank" in " ".join(read.rows[1].unavailable)
    assert isclose(page.pe[0].value, page.bank.pe)


def test_funds_get_no_company_read_even_if_stored_as_equity() -> None:
    assert not is_company(SimpleNamespace(ticker="SPY", asset_class="equity"))
    assert not is_company(SimpleNamespace(ticker="XYZ", asset_class="etf"))
    assert is_company(SimpleNamespace(ticker="MSFT", asset_class="equity"))


def test_compare_carries_pe_and_loss() -> None:
    loss = _name("LOSS", ttm=[_ttm(date(2026, 6, 30), net_income=-5.0)])
    revisions = [
        SimpleNamespace(
            as_of=TODAY, period="+1y", eps_current=5.0, eps_30d=5.0, eps_90d=4.0,
            up_30d=1, down_30d=0,
        )
    ]  # fmt: skip
    both = [loss, _company(revisions=revisions)]
    rows = build_compare(both, _bench(), requested=[], missing=[], today=TODAY).rows
    assert rows[0].pe[0].status == "loss" and rows[0].pe[0].value is None
    assert [item.basis for item in rows[1].pe] == ["ttm_gaap", "consensus"]
    assert isclose(rows[1].pe[1].value, rows[1].price.close / 5.0)
