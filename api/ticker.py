"""Ticker and Compare pages: one name's desk metrics, history, technicals and risk.

Everything comes from Postgres. The only read-time math is on stored rows: technicals
and fallback risk on stored bars, EV for names outside the valuation universe, and the
desk ratios in `analytics/desk.py`. Compare reuses the per-name blocks so a number never
differs between the two pages.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from analytics.bank import BankRead
from analytics.corr import paired_returns, pearson
from analytics.desk import (
    accrual_from_fy,
    fcf_yield,
    financing_gap,
    interest_coverage,
    nd_ebitda,
    share_change,
)
from analytics.multiples import EarningsMultiple
from analytics.risk import snapshot as risk_snapshot
from analytics.rrg import align_pair
from analytics.splits import ShareBasis
from analytics.street import RevisionRead
from analytics.technicals import indexed, relative_return, technicals
from api.schemas import (
    CompareResponse,
    CompareRow,
    DynamicsCorr,
    DynamicsOverlay,
    DynamicsPoint,
    EarningsMultipleRow,
    TickerBank,
    TickerDesk,
    TickerEvent,
    TickerFyRow,
    TickerIdentity,
    TickerNews,
    TickerPrice,
    TickerQuarterRow,
    TickerResponse,
    TickerRisk,
    TickerTechnicals,
    TickerTtmRow,
)
from store.catalog import load_universes
from store.repos import (
    adj_closes_for_instrument_ids,
    closes_for_instrument_ids,
    instrument_by_ticker,
    latest_eps_revisions,
    latest_risk_stats,
    latest_valuation_map,
    metric_fy_history,
    metric_ttm_history,
    news_for_name,
    opportunity_score_map,
    quarters_known_on,
    splits_for_instrument_ids,
    universes_for_instrument,
    upcoming_events_for_ticker,
)
from store.tickers import tv_symbol

BENCHMARK = "SPY"
STALE_AFTER_DAYS = 5
YEAR_AGO = (300, 430)
QUARTER_YEAR_AGO = (340, 395)
MAX_COMPARE = 6
NO_BARS_HINT = "No stored daily bars. Add the ticker to the Watchlist to hydrate it."
UNTRACKED_HINT = "Outside every universe: daily bars are not refreshed. Add it to the Watchlist."
LOOKBACK_DAYS = 400

Series = list[tuple[date, float]]
Returns = dict[str, float | None]


@dataclass
class NameInputs:
    instrument: Any
    universes: list[str] = field(default_factory=list)
    # Curated bank (Phase 1.15): bank read instead of the EV/EBITDA desk.
    bank: bool = False
    closes: Series = field(default_factory=list)
    adj_closes: Series = field(default_factory=list)
    ttm: list[Any] = field(default_factory=list)
    # Discrete quarters, loaded for foreign listings only.
    quarters: list[Any] = field(default_factory=list)
    fy: list[Any] = field(default_factory=list)
    # Yahoo split events (date, ratio): TTM share counts are put on the close basis.
    splits: list[tuple[date, Any]] = field(default_factory=list)
    valuation: Any | None = None
    score: Any | None = None
    ranked: int = 0
    risk: Any | None = None
    events: list[Any] = field(default_factory=list)
    news: list[Any] = field(default_factory=list)
    revisions: list[Any] = field(default_factory=list)

    @property
    def currency(self) -> str | None:
        return getattr(self.instrument, "currency", None)


@dataclass
class Benchmarks:
    """Adjusted closes for SPY / QQQ and the sector ETFs, plus sector → ETF ticker."""

    adj: dict[str, Series] = field(default_factory=dict)
    sector_etf: dict[str, str] = field(default_factory=dict)

    def for_name(self, item: NameInputs) -> Benchmarks:
        """None for a foreign listing: its return in its own currency minus SPY's in dollars
        would mix the company with the exchange rate."""
        return self if item.currency is None else Benchmarks()


def build_ticker(item: NameInputs, bench: Benchmarks, *, today: date) -> TickerResponse:
    price = _price(item.closes)
    return TickerResponse(
        stale=price is None or (today - price.as_of).days > STALE_AFTER_DAYS,
        identity=_identity(item, bench),
        price=price,
        desk=None if item.bank else _desk(item, price),
        bank=_bank(item, price) if item.bank else None,
        pe=earnings_multiples(item, price),
        quarters=quarter_rows(item.quarters),
        ttm=[_ttm_row(row) for row in item.ttm],
        fy=[_fy_row(row) for row in item.fy],
        technicals=_technicals(item, bench),
        risk=_risk(item, bench),
        events=[TickerEvent(date=row.date, title=row.title, kind=row.kind) for row in item.events],
        news=[
            TickerNews(
                published_at=row.published_at,
                title=row.title,
                url=row.url,
                publisher=row.publisher,
            )
            for row in item.news
        ],
        hint=_hint(item),
    )


def _hint(item: NameInputs) -> str | None:
    if not item.closes:
        return NO_BARS_HINT
    if not item.universes:
        return UNTRACKED_HINT
    return None


def build_compare(
    items: Sequence[NameInputs],
    bench: Benchmarks,
    *,
    requested: Sequence[str],
    missing: Sequence[str],
    today: date,
) -> CompareResponse:
    rows: list[CompareRow] = []
    for item in items:
        price = _price(item.closes)
        rows.append(
            CompareRow(
                identity=_identity(item, bench),
                price=price,
                # EV-based desk metrics mean nothing for a bank; Compare shows them blank.
                desk=None if item.bank else _desk(item, price),
                pe=earnings_multiples(item, price),
                technicals=_technicals(item, bench),
                risk=_risk(item, bench),
            )
        )
    as_of = max((row.price.as_of for row in rows if row.price), default=None)
    overlay = [
        DynamicsOverlay(ticker=item.instrument.ticker, name=item.instrument.name, points=points)
        for item in items
        if (points := _indexed_points(item.adj_closes))
    ]
    spy = _indexed_points(bench.adj.get(BENCHMARK, []))
    if spy and BENCHMARK not in {item.instrument.ticker for item in items}:
        overlay.append(DynamicsOverlay(ticker=BENCHMARK, name="S&P 500", points=spy))
    return CompareResponse(
        as_of=as_of,
        stale=as_of is None or (today - as_of).days > STALE_AFTER_DAYS,
        benchmark=BENCHMARK,
        tickers=list(requested),
        missing=list(missing),
        rows=rows,
        corr=_corr(items),
        overlay=overlay,
    )


def parse_tickers(raw: str) -> list[str]:
    out: list[str] = []
    for part in raw.split(","):
        ticker = part.strip().upper()
        if ticker and ticker not in out:
            out.append(ticker)
    return out[:MAX_COMPARE]


def _identity(item: NameInputs, bench: Benchmarks) -> TickerIdentity:
    inst = item.instrument
    sector = getattr(inst, "sector", None)
    return TickerIdentity(
        ticker=inst.ticker,
        name=inst.name,
        exchange=getattr(inst, "exchange", None),
        sector=sector,
        industry=getattr(inst, "industry", None),
        cik=getattr(inst, "cik", None),
        currency=item.currency,
        universes=item.universes,
        tv_symbol=tv_symbol(inst.ticker),
        sector_etf=bench.sector_etf.get(sector) if sector else None,
    )


def _price(closes: Series) -> TickerPrice | None:
    if not closes:
        return None
    day, close = closes[-1]
    change = None
    if len(closes) > 1 and closes[-2][1]:
        change = close / closes[-2][1] - 1.0
    return TickerPrice(as_of=day, close=close, change_1d=change)


def _desk(item: NameInputs, price: TickerPrice | None) -> TickerDesk | None:
    latest = item.ttm[-1] if item.ttm else None
    # valuation_daily is only refreshed for current members; a former member's row is stale.
    value = item.valuation if "valuation" in item.universes else None
    if latest is None and value is None:
        return None
    split_shares = split_basis_shares(item)
    shares = split_shares.get(getattr(latest, "as_of", None))
    net_debt = _num(getattr(latest, "net_debt", None))
    ebitda = _num(getattr(latest, "ebitda", None))
    market_cap = price.close * shares if price and shares else None
    ev = _num(getattr(value, "ev", None))
    basis = "valuation_daily" if ev is not None else None
    if ev is None and market_cap is not None and net_debt is not None:
        ev, basis = market_cap + net_debt, "read_time"
    multiple = _num(getattr(value, "ev_ebitda", None))
    if multiple is None and ev is not None and ebitda and ebitda > 0:
        multiple = ev / ebitda
    prior = year_ago(item.ttm)
    score = item.score
    return TickerDesk(
        ttm_as_of=getattr(latest, "as_of", None),
        ttm_source=getattr(latest, "source", None),
        valuation_as_of=getattr(value, "as_of", None),
        ev_basis=basis,
        market_cap=market_cap,
        ev=ev,
        ev_ebitda=multiple,
        pctile_5y=_num(getattr(value, "pctile_5y", None)),
        comparable=bool(getattr(value, "comparable", False)),
        sample_size=getattr(value, "sample_size", None),
        fcf_yield=fcf_yield(getattr(latest, "fcf", None), ev),
        nd_ebitda=nd_ebitda(net_debt, ebitda),
        ebitda_growth_1y=_num(getattr(value, "ebitda_growth_1y", None))
        if value is not None
        else _growth(ebitda, _num(getattr(prior, "ebitda", None))),
        revenue_growth_1y=_growth(
            _num(getattr(latest, "revenue", None)), _num(getattr(prior, "revenue", None))
        ),
        interest_coverage=interest_coverage(
            getattr(latest, "ebit", None), getattr(latest, "interest_expense", None)
        ),
        share_change_1y=share_change(shares, split_shares.get(getattr(prior, "as_of", None))),
        financing_gap=financing_gap(
            getattr(latest, "capex", None), getattr(latest, "cfo", None), market_cap
        ),
        accrual=accrual_from_fy(item.fy[-1] if item.fy else None),
        rank=getattr(score, "rank", None),
        ranked=(item.ranked or None) if score is not None else None,
        trap=getattr(score, "trap", None),
    )


def earnings_multiples(item: NameInputs, price: TickerPrice | None) -> list[EarningsMultipleRow]:
    """P/E on TTM GAAP net income, then on stored consensus EPS. Display only."""
    latest = item.ttm[-1] if item.ttm else None
    day = getattr(latest, "as_of", None)
    shares = split_basis_shares(item).get(day)
    income = _num(getattr(latest, "net_income", None))
    trailing = EarningsMultiple.of(price.close * shares if price and shares else None, income)
    rows = [
        EarningsMultipleRow(
            basis="ttm_gaap",
            label="P/E TTM (GAAP)",
            earnings=income,
            value=trailing.value,
            status=trailing.status,
            as_of=day,
        )
    ]
    for read in RevisionRead.fiscal_years(item.revisions):
        forward = EarningsMultiple.of(price.close if price else None, read.eps)
        rows.append(
            EarningsMultipleRow(
                basis="consensus",
                label=f"P/E {read.label.lower()} (consensus)",
                period=read.period,
                earnings=read.eps,
                value=forward.value,
                status=forward.status,
                as_of=item.revisions[0].as_of,
            )
        )
    return rows


def _bank(item: NameInputs, price: TickerPrice | None) -> TickerBank | None:
    read = BankRead.from_ttm(item.ttm, price.close if price else None)
    if read is None:
        return None
    return TickerBank(
        ttm_as_of=read.ttm_as_of,
        source=read.source,
        market_cap=read.market_cap,
        net_income=read.net_income,
        equity=read.equity,
        pe=read.pe,
        pb=read.pb,
        roe=read.roe,
        roe_basis=read.roe_basis,
    )


def aligned_returns(own: Series, bench: Series) -> tuple[Returns, Returns]:
    """Trailing returns of both series ending on the last day they share.

    Bars are not always refreshed together: a name stopped in October must not be compared
    with the benchmark's December return.
    """
    shared = {day for day, _value in own} & {day for day, _value in bench}
    if not shared:
        return {}, {}
    end = max(shared)
    left, right = ([row for row in series if row[0] <= end] for series in (own, bench))
    a, b = technicals(left, left), technicals(right, right)
    return (a.returns if a else {}), (b.returns if b else {})


def _technicals(item: NameInputs, bench: Benchmarks) -> TickerTechnicals | None:
    snap = technicals(item.closes, item.adj_closes)
    if snap is None:
        return None
    bench = bench.for_name(item)
    etf = bench.sector_etf.get(getattr(item.instrument, "sector", None) or "")
    own_spy, spy = aligned_returns(item.adj_closes, bench.adj.get(BENCHMARK, []))
    own_etf, sector = aligned_returns(item.adj_closes, bench.adj.get(etf, []))
    ret = snap.returns
    return TickerTechnicals(
        as_of=snap.as_of,
        sma_20=snap.sma.get(20),
        sma_50=snap.sma.get(50),
        sma_100=snap.sma.get(100),
        sma_200=snap.sma.get(200),
        vs_sma_20=snap.vs_sma.get(20),
        vs_sma_50=snap.vs_sma.get(50),
        vs_sma_100=snap.vs_sma.get(100),
        vs_sma_200=snap.vs_sma.get(200),
        rsi_14=snap.rsi_14,
        high_52w=snap.high_52w,
        low_52w=snap.low_52w,
        vs_high_52w=snap.vs_high_52w,
        ret_1w=ret.get("1w"),
        ret_1m=ret.get("1m"),
        ret_3m=ret.get("3m"),
        ret_6m=ret.get("6m"),
        ret_1y=ret.get("1y"),
        rel_spy_3m=relative_return(own_spy.get("3m"), spy.get("3m")),
        rel_spy_1y=relative_return(own_spy.get("1y"), spy.get("1y")),
        rel_sector_3m=relative_return(own_etf.get("3m"), sector.get("3m")),
        rel_sector_1y=relative_return(own_etf.get("1y"), sector.get("1y")),
    )


def _risk(item: NameInputs, bench: Benchmarks) -> TickerRisk | None:
    stored = item.risk
    if stored is not None:
        return TickerRisk(
            as_of=stored.as_of,
            source="risk_stats",
            sessions=stored.sessions,
            vol_3m=_num(stored.vol_3m),
            vol_1y=_num(stored.vol_1y),
            downside_vol_1y=_num(stored.downside_vol_1y),
            beta_spy=_num(stored.beta_spy),
            beta_qqq=_num(stored.beta_qqq),
            corr_spy=_num(stored.corr_spy),
            max_drawdown_1y=_num(stored.max_drawdown_1y),
            drawdown=_num(stored.drawdown),
        )
    bench = bench.for_name(item)
    snap = risk_snapshot(
        item.adj_closes, spy=bench.adj.get(BENCHMARK, []), qqq=bench.adj.get("QQQ", [])
    )
    if snap is None:
        return None
    return TickerRisk(
        as_of=snap.as_of,
        source="read_time",
        sessions=snap.sessions,
        vol_3m=snap.vol_3m,
        vol_1y=snap.vol_1y,
        downside_vol_1y=snap.downside_vol_1y,
        beta_spy=snap.beta_spy,
        beta_qqq=snap.beta_qqq,
        corr_spy=snap.corr_spy,
        max_drawdown_1y=snap.max_drawdown_1y,
        drawdown=snap.drawdown,
    )


def _corr(items: Sequence[NameInputs]) -> DynamicsCorr | None:
    names = [item for item in items if item.adj_closes]
    if len(names) < 2:
        return None
    window = [item.adj_closes[-253:] for item in names]
    matrix: list[list[float | None]] = []
    for item, left in zip(names, window, strict=True):
        row: list[float | None] = []
        for other, right in zip(names, window, strict=True):
            if item.currency != other.currency:
                row.append(None)  # it would measure the exchange rate too
                continue
            _dates, a, b = align_pair(left, right)
            ra, rb = paired_returns(a, b)
            row.append(pearson(ra, rb))
        matrix.append(row)
    return DynamicsCorr(
        window=min(len(series) for series in window) - 1,
        tickers=[item.instrument.ticker for item in names],
        matrix=matrix,
    )


def _indexed_points(series: Series) -> list[DynamicsPoint]:
    return [DynamicsPoint(date=day, value=value) for day, value in indexed(series)]


def split_basis_shares(item: NameInputs) -> dict[date, float]:
    """TTM share counts by as_of, on the split basis of Yahoo's closes."""
    rows = [
        (row.as_of, float(row.shares))
        for row in item.ttm
        if getattr(row, "shares", None) is not None and row.shares > 0
    ]
    adjusted = ShareBasis(item.splits).adjust(rows)
    return {day: count for (day, _raw), count in zip(rows, adjusted, strict=True)}


def year_ago(rows: Sequence[Any]) -> Any | None:
    if not rows:
        return None
    anchor = rows[-1].as_of
    lo, hi = YEAR_AGO
    candidates = [row for row in rows[:-1] if lo <= (anchor - row.as_of).days <= hi]
    if not candidates:
        return None
    return min(candidates, key=lambda row: abs((anchor - row.as_of).days - 365))


def _growth(now: float | None, before: float | None) -> float | None:
    if now is None or before is None or before <= 0:
        return None
    return now / before - 1.0


def quarter_rows(rows: Sequence[Any]) -> list[TickerQuarterRow]:
    """Oldest first. Growth is against the same quarter a year before, never the previous one."""
    lo, hi = QUARTER_YEAR_AGO
    out = []
    for row in rows:
        prior = next((p for p in rows if lo <= (row.period_end - p.period_end).days <= hi), None)
        revenue = float(row.revenue)
        gross, ebit = _num(row.gross_profit), _num(row.ebit)
        out.append(
            TickerQuarterRow(
                period_end=row.period_end,
                revenue=revenue,
                revenue_growth_1y=_growth(revenue, _num(getattr(prior, "revenue", None))),
                gross_margin=gross / revenue if gross is not None and revenue > 0 else None,
                ebit=ebit,
                ebit_margin=ebit / revenue if ebit is not None and revenue > 0 else None,
                cfo=_num(row.cfo),
                source=row.source,
            )
        )
    return out


def _ttm_row(row: Any) -> TickerTtmRow:
    return TickerTtmRow(
        as_of=row.as_of,
        revenue=_num(row.revenue),
        ebitda=_num(row.ebitda),
        ebit=_num(getattr(row, "ebit", None)),
        cfo=_num(getattr(row, "cfo", None)),
        capex=_num(getattr(row, "capex", None)),
        fcf=_num(row.fcf),
        net_debt=_num(row.net_debt),
        interest_expense=_num(getattr(row, "interest_expense", None)),
        shares=_num(row.shares),
        net_income=_num(getattr(row, "net_income", None)),
        equity=_num(getattr(row, "equity", None)),
        source=str(getattr(row, "source", "sec")),
    )


def _fy_row(row: Any) -> TickerFyRow:
    return TickerFyRow(
        as_of=row.as_of,
        fiscal_year=row.fiscal_year,
        revenue=_num(row.revenue),
        net_income=_num(row.net_income),
        cfo=_num(row.cfo),
        ebit=_num(row.ebit),
        gross_profit=_num(row.gross_profit),
        long_term_debt=_num(row.long_term_debt),
        equity=_num(row.equity),
        shares=_num(row.shares),
    )


def _num(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)


def load_names(
    db: Any, tickers: Sequence[str], *, today: date
) -> tuple[list[NameInputs], list[str]]:
    """Stored inputs for each ticker, in request order. Unknown tickers come back as missing."""
    found = []
    missing: list[str] = []
    for ticker in tickers:
        instrument = instrument_by_ticker(db, ticker)
        if instrument is None:
            missing.append(ticker)
        else:
            found.append(instrument)
    ids = [item.id for item in found]
    start = today - timedelta(days=LOOKBACK_DAYS)
    closes = closes_for_instrument_ids(db, ids, start=start)
    adj = adj_closes_for_instrument_ids(db, ids, start=start)
    ttm = metric_ttm_history(db, ids)
    fy = metric_fy_history(db, ids)
    splits = splits_for_instrument_ids(db, ids)
    values = latest_valuation_map(db, ids)
    scores, ranked = opportunity_score_map(db, ids)
    risk = latest_risk_stats(db, ids)
    banks = load_universes().valuation.bank_tickers
    items = [
        NameInputs(
            instrument=inst,
            universes=universes_for_instrument(db, inst.id),
            bank=inst.ticker.upper() in banks,
            closes=_floats(closes.get(inst.id, [])),
            adj_closes=_floats(adj.get(inst.id, [])),
            ttm=ttm.get(inst.id, []),
            quarters=quarters_known_on(db, inst.id, today) if inst.currency else [],
            fy=fy.get(inst.id, []),
            splits=splits.get(inst.id, []),
            valuation=values.get(inst.id),
            score=scores.get(inst.id),
            ranked=ranked,
            risk=risk.get(inst.id),
            events=upcoming_events_for_ticker(db, inst.ticker, start=today),
            news=news_for_name(db, inst.ticker, _name_hint(inst.name)),
            revisions=latest_eps_revisions(db, inst.id),
        )
        for inst in found
    ]
    return items, missing


def load_benchmarks(db: Any, *, today: date) -> Benchmarks:
    catalog = load_universes()
    sector_etf = {
        item.sector: item.ticker
        for item in catalog.tape.instruments
        if item.role == "sector" and item.sector
    }
    wanted = [BENCHMARK, "QQQ", *sector_etf.values()]
    found = {item.ticker: item.id for t in wanted if (item := instrument_by_ticker(db, t))}
    adj = adj_closes_for_instrument_ids(
        db, list(found.values()), start=today - timedelta(days=LOOKBACK_DAYS)
    )
    return Benchmarks(
        adj={
            ticker: _floats(adj.get(instrument_id, [])) for ticker, instrument_id in found.items()
        },
        sector_etf=sector_etf,
    )


def _floats(rows: Sequence[tuple[date, Any]]) -> Series:
    return [(day, float(value)) for day, value in rows if value is not None]


def _name_hint(name: str | None) -> str | None:
    """First word of the company name when it is distinctive enough to match headlines."""
    if not name:
        return None
    word = name.split()[0].strip(",.").removesuffix("'s")
    return word if len(word) >= 5 else None
