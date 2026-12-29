from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from analytics.small_cap import Filer, SmallCapScreen
from ingest.sec.parse import deposits_held
from ingest.yahoo.errors import YahooError, YahooHttpError
from jobs.build_small_caps import Candidate, SmallCapBuild
from store.canonical import DailyBar, MetricQuarter, MetricTtm, SecTicker, StockSplit
from store.catalog import SmallCapConfig, load_universes

TODAY = date(2026, 12, 29)
SCREEN = SmallCapScreen(SmallCapConfig(), today=TODAY)
ENDS = [date(2025, 9, 30), date(2025, 12, 31), date(2026, 3, 31), date(2026, 6, 30)]
ENDS.append(date(2026, 9, 30))
SHARES = [(ENDS[-1], 50_000_000.0)]


def _filer(revenue: int = 200_000_000, shares: int | None = 50_000_000, quarters: int = 5) -> Filer:
    ttm = MetricTtm(
        cik="0000000001",
        as_of=ENDS[-1],
        revenue=Decimal(revenue),
        ebitda=Decimal(-5_000_000),
        shares=None if shares is None else Decimal(shares),
    )
    rows = [
        MetricQuarter(cik=ttm.cik, period_end=end, filed_at=end, revenue=Decimal(revenue) / 4)
        for end in ENDS[-quarters:]
    ]
    return Filer(ttm, tuple(rows))


def _bars(price: str = "10", volume: int = 500_000, last: date = TODAY) -> list[DailyBar]:
    close = Decimal(price)
    return [
        DailyBar(
            yahoo_symbol="X",
            date=last - timedelta(days=back),
            open=close,
            high=close,
            low=close,
            close=close,
            adj_close=close,
            volume=volume,
        )
        for back in range(80, -1, -1)
    ]


def test_a_company_that_loses_money_is_still_a_candidate() -> None:
    assert SCREEN.filing_gap(_filer()) is None
    assert SCREEN.price_gap(SHARES, _bars(), []) is None


@pytest.mark.parametrize(
    ("filer", "rule"),
    [
        (Filer(None), "no_quarters"),
        (_filer(revenue=49_000_000), "revenue"),
        (_filer(revenue=1_000_000_000), "revenue"),
        (_filer(shares=None), "no_shares"),
        (_filer(quarters=4), "no_quarters"),
    ],
)
def test_filing_rules(filer: Filer, rule: str) -> None:
    assert SCREEN.filing_gap(filer) == rule


def test_bank_is_out_and_customer_deposits_are_not_a_bank() -> None:
    filer = _filer()
    bank = replace(filer, deposits=Decimal(5_000_000_000))
    assert SCREEN.filing_gap(bank) == "bank"
    assert SCREEN.filing_gap(replace(filer, deposits=Decimal(3_000_000))) is None


def test_deposits_are_read_on_the_date_of_the_last_quarter() -> None:
    rows = [
        {"end": "2026-06-30", "val": 9, "filed": "2026-08-01"},
        {"end": "2026-09-30", "val": 7, "filed": "2026-11-01"},
    ]
    payload = {"facts": {"us-gaap": {"Deposits": {"units": {"USD": rows}}}}}
    assert deposits_held(payload, ENDS[-1]) == 7
    assert deposits_held(payload, date(2027, 3, 31)) is None
    assert deposits_held({}, ENDS[-1]) is None


def test_old_filing_is_out() -> None:
    late = SmallCapScreen(SmallCapConfig(), today=date(2027, 5, 1))
    assert late.filing_gap(_filer()) == "old_filing"


def test_several_versions_of_one_quarter_count_once() -> None:
    filer = _filer(quarters=3)
    twice = Filer(filer.latest, (*filer.quarters, *filer.quarters))
    assert SCREEN.filing_gap(twice) == "no_quarters"


@pytest.mark.parametrize(
    ("bars", "rule"),
    [
        ([], "not_trading"),
        (_bars(last=date(2026, 12, 1)), "not_trading"),
        (_bars(price="1.9"), "market_cap"),
        (_bars(price="101"), "market_cap"),
        (_bars(volume=50_000), "traded_value"),
    ],
)
def test_price_rules(bars: list[DailyBar], rule: str) -> None:
    assert SCREEN.price_gap(SHARES, bars, []) == rule


def test_reverse_split_after_the_filing_does_not_inflate_the_size() -> None:
    """1:20 in December: 50M filed shares are 2.5M now, so $10 is $25M and not $500M."""
    split = StockSplit(yahoo_symbol="X", date=date(2026, 12, 10), ratio=Decimal("0.05"))
    assert SmallCapScreen.market_cap(SHARES, _bars(), [split]) == Decimal(25_000_000)
    assert SCREEN.price_gap(SHARES, _bars(), [split]) == "market_cap"


class _Yahoo:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def fetch_history(self, symbol: str, *, range_: str):
        raise self._error


def _candidates(count: int) -> list[Candidate]:
    return [
        Candidate(SecTicker(cik=str(n), ticker=f"T{n}", name="x", exchange="NYSE"), _filer())
        for n in range(count)
    ]


def test_rate_limit_stops_the_run() -> None:
    run = SmallCapBuild(None, _Yahoo(YahooHttpError("slow down", status_code=429)), SCREEN)
    with pytest.raises(RuntimeError, match="rate limited"):
        run.members(_candidates(1), {})


def test_many_unanswered_prices_leave_membership_alone() -> None:
    run = SmallCapBuild(None, _Yahoo(YahooError("no data")), SCREEN)
    with pytest.raises(RuntimeError, match="price requests failed"):
        run.members(_candidates(3), {"T0": 7})


def test_member_without_an_answer_stays() -> None:
    class Mostly:
        calls = 0

        def fetch_history(self, symbol: str, *, range_: str):
            self.calls += 1
            if self.calls == 1:
                raise YahooError("no data")
            return _bars(price="1"), []

    run = SmallCapBuild(None, Mostly(), SCREEN)
    assert run.members(_candidates(30), {"T0": 7}) == [7]
    assert run.report.out["market_cap"] == 29


def test_yaml_matches_the_contract() -> None:
    config = load_universes().small_cap
    assert (config.min_revenue_usd, config.max_revenue_usd) == (50_000_000, 1_000_000_000)
    assert (config.min_market_cap_usd, config.max_market_cap_usd) == (100_000_000, 5_000_000_000)
    assert config.exchanges == ["NYSE", "Nasdaq"]
