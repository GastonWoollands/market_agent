from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from analytics.small_cap import Filer, SmallCapScreen
from ingest.sec.errors import SecParseError
from ingest.sec.parse import deposits_held, files_domestic_forms
from ingest.yahoo.errors import YahooError, YahooHttpError, YahooParseError
from jobs.build_small_caps import Candidate, SmallCapBuild, Stored, check_size
from jobs.watchlist_add import needs_bars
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


def _with_ends(*ends: date) -> Filer:
    filer = _filer()
    rows = [filer.quarters[-1].model_copy(update={"period_end": end}) for end in ends]
    return Filer(filer.latest, tuple(rows))


def test_one_missing_quarter_does_not_hide_a_company() -> None:
    """PGEN: the fourth quarter is unknown, the third compares with the one a year before."""
    gap = _with_ends(date(2025, 3, 31), date(2025, 6, 30), ENDS[0], *ENDS[2:])
    assert SCREEN.filing_gap(gap) is None


def test_overlapping_calendars_are_not_five_quarters() -> None:
    """CHRN moved its year end: no comparable quarter a year earlier."""
    ends = (date(2025, 6, 30), date(2025, 7, 31), *ENDS[:3], ENDS[-1])
    without_year_ago = tuple(end for end in ends if end != ENDS[0])
    assert SCREEN.filing_gap(_with_ends(*without_year_ago)) == "no_quarters"


def test_foreign_filer_enters_by_hand_only() -> None:
    assert SCREEN.filing_gap(replace(_filer(), domestic=False)) == "foreign_filer"
    row = {"start": "2026-07-01", "end": "2026-09-30", "val": 1, "filed": "2026-11-01"}
    for form, domestic in (("10-Q", True), ("10-K/A", True), ("6-K", False), ("20-F", False)):
        units = {"units": {"USD": [{**row, "form": form}]}}
        payload = {"facts": {"us-gaap": {"Revenues": units}}}
        assert files_domestic_forms(payload, ENDS[-1]) is domestic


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
    parts = ("InterestBearingDepositLiabilities", "NoninterestBearingDepositLiabilities")
    split = {"facts": {"us-gaap": {name: {"units": {"USD": rows}} for name in parts}}}
    assert deposits_held(split, ENDS[-1]) == 14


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
    """Answers per symbol: bars, or the error to raise. `default` serves the rest."""

    def __init__(self, default: object, **answers: object) -> None:
        self._default = default
        self._answers = answers

    def fetch_history(self, symbol: str, *, range_: str):
        answer = self._answers.get(symbol, self._default)
        if isinstance(answer, Exception):
            raise answer
        return answer, []


def _listing(ticker: str, cik: str = "1") -> SecTicker:
    return SecTicker(cik=cik, ticker=ticker, name="x", exchange="NYSE")


def _candidates(count: int) -> list[Candidate]:
    return [Candidate(_listing(f"T{n}", str(n)), _filer()) for n in range(count)]


def _build(yahoo: _Yahoo | None = None, archive: object = None) -> SmallCapBuild:
    return SmallCapBuild(archive, yahoo, SCREEN, Stored({"0": 7}))


def test_rate_limit_stops_the_run() -> None:
    run = _build(_Yahoo(YahooHttpError("slow down", status_code=429)))
    with pytest.raises(RuntimeError, match="rate limited"):
        run.members(_candidates(1))


def test_many_unanswered_prices_leave_membership_alone() -> None:
    with pytest.raises(RuntimeError, match="price requests failed"):
        _build(_Yahoo(YahooError("down"))).members(_candidates(3))


def test_member_without_an_answer_stays() -> None:
    run = _build(_Yahoo(_bars(price="1"), T0=YahooError("timeout")))
    assert run.members(_candidates(30)) == [7]
    assert run.report.out["market_cap"] == 29


def test_member_without_prices_leaves() -> None:
    """Yahoo answered that the symbol has no prices: it was acquired or delisted."""
    run = _build(_Yahoo(YahooParseError("no prices")))
    assert run.members(_candidates(3)) == []
    assert run.report.out["not_trading"] == 3


def test_member_with_unreadable_filings_stays_but_a_broken_file_stops_the_run() -> None:
    class Archive:
        def __init__(self, broken: set[str]) -> None:
            self._broken = broken

        def load(self, cik: str) -> None:
            if cik in self._broken:
                raise SecParseError("damaged zip member")

    classes = [[item.listing] for item in _candidates(30)]
    run = _build(archive=Archive({"0"}))
    assert run.candidates(classes) == []
    assert run.kept == [7]
    with pytest.raises(RuntimeError, match="filings could not be read"):
        _build(archive=Archive({str(n) for n in range(30)})).candidates(classes)


def test_liquid_class_stands_in_for_the_thin_one_but_a_warrant_does_not() -> None:
    warrant, other = _listing("AW"), _listing("AK")
    item = Candidate(_listing("A"), _filer(), (warrant, other))
    thin, busy = _bars(volume=10_000), _bars(price="10.4")
    chosen, gap = _build(_Yahoo(thin, AW=_bars(price="1"), AK=busy))._priced(item)
    assert (chosen.listing.ticker, gap) == ("AK", None)
    chosen, gap = _build(_Yahoo(thin, AW=_bars(price="1")))._priced(item)
    assert (chosen.listing.ticker, gap) == ("A", "traded_value")


def test_a_much_smaller_list_needs_the_operator() -> None:
    check_size(500, 600, allow_shrink=False)
    check_size(300, 600, allow_shrink=True)
    check_size(5, 0, allow_shrink=False)
    with pytest.raises(RuntimeError, match="membership left"):
        check_size(300, 600, allow_shrink=False)
    with pytest.raises(RuntimeError, match="membership left"):
        check_size(0, 600, allow_shrink=True)


def test_watchlist_downloads_again_when_the_stored_prices_are_old() -> None:
    assert needs_bars(None, TODAY)
    assert needs_bars(date(2026, 11, 30), TODAY)
    assert not needs_bars(date(2026, 12, 25), TODAY)


def test_yaml_matches_the_contract() -> None:
    config = load_universes().small_cap
    assert (config.min_revenue_usd, config.max_revenue_usd) == (50_000_000, 1_000_000_000)
    assert (config.min_market_cap_usd, config.max_market_cap_usd) == (100_000_000, 5_000_000_000)
    assert config.exchanges == ["NYSE", "Nasdaq"]
