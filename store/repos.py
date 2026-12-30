from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Float, cast, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import aggregate_order_by, insert
from sqlalchemy.orm import Session

from store.canonical import (
    CalendarEvent,
    DailyBar,
    IntradayBar,
    MacroPoint,
    NewsHeadline,
    OddsPoint,
    PolicyDoc,
    QuarterlyStatement,
    QuoteSnapshot,
    StockSplit,
)
from store.canonical import MetricFy as FySnapshot
from store.canonical import MetricQuarter as QuarterVersion
from store.canonical import MetricTtm as TtmSnapshot
from store.catalog import CatalogInstrument, FredSeriesItem
from store.models import (
    BarDaily,
    BarIntraday,
    CotPosition,
    CreditAnchor,
    CreditImplied,
    EpsRevisionRow,
    EventItem,
    EvidencePack,
    Instrument,
    JobRun,
    MacroObservation,
    MacroSeries,
    MetricFy,
    MetricQuarter,
    MetricTtm,
    NewsItem,
    OddsSnapshot,
    OpportunityMemoRow,
    OpportunityScore,
    OptionChainSnapshot,
    OptionsMarketStats,
    OptionStats,
    OutlookReport,
    PolicyItem,
    QuantScore,
    QuoteLatest,
    RegimeSnapshot,
    ReturnStats,
    RiskStats,
    RrgPoint,
    ScoreExclusion,
    ShortInterest,
    StockSplitRow,
    StrategySignal,
    StrategyValidation,
    Universe,
    UniverseMember,
    ValuationDaily,
)


def upsert_instrument(session: Session, item: CatalogInstrument) -> Instrument:
    stmt = insert(Instrument).values(
        ticker=item.ticker,
        yahoo_symbol=item.yahoo,
        name=item.name,
        exchange=item.exchange,
        asset_class=item.asset_class,
        sector=item.sector,
        industry=item.industry,
        cik=item.cik,
        currency=item.currency,
        is_active=True,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[Instrument.ticker],
        set_={
            "yahoo_symbol": item.yahoo,
            "name": item.name,
            "exchange": item.exchange,
            "asset_class": item.asset_class,
            # Most catalog rows carry no sector; keep the SIC-derived value already stored.
            "sector": func.coalesce(stmt.excluded.sector, Instrument.sector),
            "industry": func.coalesce(stmt.excluded.industry, Instrument.industry),
            # Catalog and watchlist rows carry no CIK; never erase the one SEC stored.
            "cik": func.coalesce(stmt.excluded.cik, Instrument.cik),
            "currency": func.coalesce(stmt.excluded.currency, Instrument.currency),
            "is_active": True,
            "updated_at": func.now(),
        },
    ).returning(Instrument)
    return session.scalars(stmt).one()


def set_instrument_profile(
    session: Session, instrument_id: int, *, sector: str | None, industry: str | None
) -> None:
    session.execute(
        update(Instrument)
        .where(Instrument.id == instrument_id)
        .values(sector=sector, industry=industry, updated_at=func.now())
    )


def upsert_universe(session: Session, name: str, description: str | None) -> Universe:
    stmt = (
        insert(Universe)
        .values(name=name, description=description)
        .on_conflict_do_update(
            index_elements=[Universe.name],
            set_={"description": description},
        )
        .returning(Universe)
    )
    return session.scalars(stmt).one()


def ensure_membership(session: Session, universe_id: int, instrument_id: int) -> None:
    stmt = (
        insert(UniverseMember)
        .values(universe_id=universe_id, instrument_id=instrument_id)
        .on_conflict_do_nothing(index_elements=["universe_id", "instrument_id"])
    )
    session.execute(stmt)


def drop_membership(session: Session, universe_id: int, instrument_id: int) -> bool:
    result = session.execute(
        delete(UniverseMember).where(
            UniverseMember.universe_id == universe_id,
            UniverseMember.instrument_id == instrument_id,
        )
    )
    return bool(result.rowcount)


def universe_by_name(session: Session, name: str) -> Universe | None:
    return session.execute(select(Universe).where(Universe.name == name)).scalar_one_or_none()


def instrument_by_ticker(session: Session, ticker: str) -> Instrument | None:
    return session.execute(
        select(Instrument).where(Instrument.ticker == ticker)
    ).scalar_one_or_none()


def search_instruments(session: Session, query: str, *, limit: int = 20) -> list[Instrument]:
    trimmed = query.strip()
    if not trimmed:
        return []
    pattern = f"%{trimmed}%"
    stmt = (
        select(Instrument)
        .where(
            Instrument.is_active.is_(True),
            or_(Instrument.ticker.ilike(pattern), Instrument.name.ilike(pattern)),
        )
        .order_by(Instrument.ticker)
        .limit(limit)
    )
    return list(session.execute(stmt).scalars())


def instruments_in_universes(session: Session, names: Sequence[str]) -> list[Instrument]:
    if not names:
        return []
    stmt = (
        select(Instrument)
        .join(UniverseMember, UniverseMember.instrument_id == Instrument.id)
        .join(Universe, Universe.id == UniverseMember.universe_id)
        .where(Universe.name.in_(list(names)), Instrument.is_active.is_(True))
        .order_by(Instrument.ticker)
    )
    seen: set[int] = set()
    out: list[Instrument] = []
    for item in session.execute(stmt).scalars():
        if item.id in seen:
            continue
        seen.add(item.id)
        out.append(item)
    return out


def universe_size(session: Session, name: str) -> int:
    stmt = (
        select(func.count())
        .select_from(UniverseMember)
        .join(Universe, Universe.id == UniverseMember.universe_id)
        .where(Universe.name == name)
    )
    return int(session.execute(stmt).scalar_one())


def recent_job_runs(session: Session, job_name: str, *, limit: int = 20) -> list[JobRun]:
    stmt = (
        select(JobRun)
        .where(JobRun.job_name == job_name)
        .order_by(JobRun.started_at.desc())
        .limit(limit)
    )
    return list(session.execute(stmt).scalars())


def latest_jobs(session: Session) -> list[JobRun]:
    latest = (
        select(
            JobRun.job_name,
            func.max(JobRun.started_at).label("started_at"),
        )
        .group_by(JobRun.job_name)
        .subquery()
    )
    stmt = (
        select(JobRun)
        .join(
            latest,
            (JobRun.job_name == latest.c.job_name) & (JobRun.started_at == latest.c.started_at),
        )
        .order_by(JobRun.job_name)
    )
    return list(session.execute(stmt).scalars())


def instruments_in_universe(session: Session, name: str) -> list[Instrument]:
    stmt = (
        select(Instrument)
        .join(UniverseMember, UniverseMember.instrument_id == Instrument.id)
        .join(Universe, Universe.id == UniverseMember.universe_id)
        .where(Universe.name == name, Instrument.is_active.is_(True))
        .order_by(Instrument.ticker)
    )
    return list(session.execute(stmt).scalars())


def universe_equity_tickers(session: Session, name: str) -> list[str]:
    """Stored members of a universe (not the yaml seed), indices excluded."""
    return sorted(
        {
            item.ticker.upper()
            for item in instruments_in_universe(session, name)
            if not item.ticker.startswith("^")
        }
    )


def upsert_daily_bars(
    session: Session,
    instrument_id: int,
    bars: list[DailyBar],
    *,
    source: str = "yahoo",
) -> int:
    if not bars:
        return 0
    rows = [
        {
            "instrument_id": instrument_id,
            "date": bar.date,
            "o": bar.open,
            "h": bar.high,
            "l": bar.low,
            "c": bar.close,
            "adj_c": bar.adj_close,
            "volume": bar.volume,
            "source": source,
        }
        for bar in bars
    ]
    stmt = insert(BarDaily).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "date"],
        set_={
            "o": stmt.excluded.o,
            "h": stmt.excluded.h,
            "l": stmt.excluded.l,
            "c": stmt.excluded.c,
            "adj_c": stmt.excluded.adj_c,
            "volume": stmt.excluded.volume,
            "source": stmt.excluded.source,
        },
    )
    session.execute(stmt)
    return len(rows)


def upsert_stock_splits(
    session: Session,
    instrument_id: int,
    splits: Sequence[StockSplit],
    *,
    source: str = "yahoo",
) -> int:
    if not splits:
        return 0
    rows = [
        {"instrument_id": instrument_id, "date": item.date, "ratio": item.ratio, "source": source}
        for item in splits
    ]
    stmt = insert(StockSplitRow).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "date"],
        set_={"ratio": stmt.excluded.ratio, "source": stmt.excluded.source},
    )
    session.execute(stmt)
    return len(rows)


def splits_for_instrument_ids(
    session: Session, instrument_ids: Sequence[int]
) -> dict[int, list[tuple[date, Decimal]]]:
    """Split events per instrument, oldest first. Names without splits map to []."""
    out: dict[int, list[tuple[date, Decimal]]] = {int(item): [] for item in instrument_ids}
    if not instrument_ids:
        return out
    stmt = (
        select(StockSplitRow.instrument_id, StockSplitRow.date, StockSplitRow.ratio)
        .where(StockSplitRow.instrument_id.in_(list(instrument_ids)))
        .order_by(StockSplitRow.instrument_id, StockSplitRow.date)
    )
    for instrument_id, day, ratio in session.execute(stmt):
        out.setdefault(instrument_id, []).append((day, ratio))
    return out


def upsert_intraday_bars(
    session: Session,
    instrument_id: int,
    bars: list[IntradayBar],
) -> int:
    if not bars:
        return 0
    rows = [
        {
            "instrument_id": instrument_id,
            "ts": bar.ts,
            "interval": bar.interval,
            "o": bar.open,
            "h": bar.high,
            "l": bar.low,
            "c": bar.close,
            "volume": bar.volume,
        }
        for bar in bars
    ]
    stmt = insert(BarIntraday).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "ts", "interval"],
        set_={
            "o": stmt.excluded.o,
            "h": stmt.excluded.h,
            "l": stmt.excluded.l,
            "c": stmt.excluded.c,
            "volume": stmt.excluded.volume,
        },
    )
    session.execute(stmt)
    return len(rows)


def intraday_closes(
    session: Session,
    instrument_ids: Sequence[int],
    *,
    interval: str = "5m",
    since: datetime | None = None,
) -> dict[int, list[tuple[datetime, Decimal]]]:
    if not instrument_ids:
        return {}
    stmt = select(BarIntraday.instrument_id, BarIntraday.ts, BarIntraday.close).where(
        BarIntraday.instrument_id.in_(list(instrument_ids)),
        BarIntraday.interval == interval,
    )
    if since is not None:
        stmt = stmt.where(BarIntraday.ts >= since)
    stmt = stmt.order_by(BarIntraday.instrument_id, BarIntraday.ts)
    out: dict[int, list[tuple[datetime, Decimal]]] = {int(item): [] for item in instrument_ids}
    for instrument_id, ts, close in session.execute(stmt):
        out.setdefault(instrument_id, []).append((ts, close))
    return out


def intraday_closes_for_tickers(
    session: Session,
    tickers: Sequence[str],
    *,
    interval: str = "5m",
    since: datetime | None = None,
) -> dict[str, list[tuple[datetime, Decimal]]]:
    if not tickers:
        return {}
    stmt = (
        select(Instrument.ticker, BarIntraday.ts, BarIntraday.close)
        .join(BarIntraday, BarIntraday.instrument_id == Instrument.id)
        .where(Instrument.ticker.in_(list(tickers)), BarIntraday.interval == interval)
    )
    if since is not None:
        stmt = stmt.where(BarIntraday.ts >= since)
    stmt = stmt.order_by(Instrument.ticker, BarIntraday.ts)
    out: dict[str, list[tuple[datetime, Decimal]]] = {ticker: [] for ticker in tickers}
    for ticker, ts, close in session.execute(stmt):
        out.setdefault(ticker, []).append((ts, close))
    return out


def upsert_quotes(
    session: Session,
    quotes: list[tuple[int, QuoteSnapshot]],
    *,
    source: str = "yahoo",
) -> int:
    if not quotes:
        return 0
    rows = [
        {
            "instrument_id": instrument_id,
            "price": quote.price,
            "change_pct": quote.change_pct,
            "volume": quote.volume,
            "market_state": quote.market_state,
            "as_of": quote.as_of,
            "source": source,
            "updated_at": func.now(),
        }
        for instrument_id, quote in quotes
    ]
    stmt = insert(QuoteLatest).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id"],
        set_={
            "price": stmt.excluded.price,
            "change_pct": stmt.excluded.change_pct,
            "volume": stmt.excluded.volume,
            "market_state": stmt.excluded.market_state,
            "as_of": stmt.excluded.as_of,
            "source": stmt.excluded.source,
            "updated_at": func.now(),
        },
    )
    session.execute(stmt)
    return len(rows)


def table_count(session: Session, model: type) -> int:
    return int(session.execute(select(func.count()).select_from(model)).scalar_one())


def bar_count_for_ticker(session: Session, ticker: str) -> int:
    stmt = (
        select(func.count())
        .select_from(BarDaily)
        .join(Instrument, Instrument.id == BarDaily.instrument_id)
        .where(Instrument.ticker == ticker)
    )
    return int(session.execute(stmt).scalar_one())


def last_bar_dates(session: Session, instrument_ids: Iterable[int]) -> dict[int, date]:
    """Latest daily-bar date per instrument; names with no bar are absent."""
    ids = list(instrument_ids)
    if not ids:
        return {}
    stmt = (
        select(BarDaily.instrument_id, func.max(BarDaily.date))
        .where(BarDaily.instrument_id.in_(ids))
        .group_by(BarDaily.instrument_id)
    )
    return {instrument_id: day for instrument_id, day in session.execute(stmt)}


def recent_session_dates(session: Session, ticker: str, *, limit: int = 30) -> list[date]:
    """The market calendar as the stored bars of one benchmark ticker, oldest first."""
    stmt = (
        select(BarDaily.date)
        .join(Instrument, Instrument.id == BarDaily.instrument_id)
        .where(Instrument.ticker == ticker)
        .order_by(BarDaily.date.desc())
        .limit(limit)
    )
    return sorted(session.execute(stmt).scalars())


def intraday_count_for_ticker(session: Session, ticker: str, *, interval: str = "5m") -> int:
    stmt = (
        select(func.count())
        .select_from(BarIntraday)
        .join(Instrument, Instrument.id == BarIntraday.instrument_id)
        .where(Instrument.ticker == ticker, BarIntraday.interval == interval)
    )
    return int(session.execute(stmt).scalar_one())


@dataclass(frozen=True)
class LiveTapeRow:
    ticker: str
    name: str
    quote_price: Decimal | None
    quote_change_pct: Decimal | None
    market_state: str | None
    as_of: datetime | None
    last_close: Decimal | None
    prev_close: Decimal | None
    last_date: date | None


def live_tape_rows(session: Session, universe: str = "tape") -> list[LiveTapeRow]:
    ranked = (
        select(
            BarDaily.instrument_id,
            BarDaily.close.label("close"),
            BarDaily.date,
            func.row_number()
            .over(partition_by=BarDaily.instrument_id, order_by=BarDaily.date.desc())
            .label("rn"),
        )
    ).subquery()
    last_bar = select(ranked).where(ranked.c.rn == 1).subquery()
    prev_bar = select(ranked).where(ranked.c.rn == 2).subquery()
    stmt = (
        select(
            Instrument.ticker,
            Instrument.name,
            QuoteLatest.price,
            QuoteLatest.change_pct,
            QuoteLatest.market_state,
            QuoteLatest.as_of,
            last_bar.c.close,
            prev_bar.c.close,
            last_bar.c.date,
        )
        .join(UniverseMember, UniverseMember.instrument_id == Instrument.id)
        .join(Universe, Universe.id == UniverseMember.universe_id)
        .outerjoin(QuoteLatest, QuoteLatest.instrument_id == Instrument.id)
        .outerjoin(last_bar, last_bar.c.instrument_id == Instrument.id)
        .outerjoin(prev_bar, prev_bar.c.instrument_id == Instrument.id)
        .where(Universe.name == universe, Instrument.is_active.is_(True))
        .order_by(Instrument.ticker)
    )
    return [
        LiveTapeRow(
            ticker=ticker,
            name=name,
            quote_price=quote_price,
            quote_change_pct=quote_change,
            market_state=market_state,
            as_of=as_of,
            last_close=last_close,
            prev_close=prev_close,
            last_date=last_date,
        )
        for (
            ticker,
            name,
            quote_price,
            quote_change,
            market_state,
            as_of,
            last_close,
            prev_close,
            last_date,
        ) in session.execute(stmt)
    ]


def upsert_macro_series(session: Session, item: FredSeriesItem, *, source: str = "fred") -> None:
    stmt = (
        insert(MacroSeries)
        .values(
            id=item.id,
            name=item.name,
            unit=item.unit,
            source=source,
            fred_id=item.id,
        )
        .on_conflict_do_update(
            index_elements=[MacroSeries.id],
            set_={
                "name": item.name,
                "unit": item.unit,
                "source": source,
                "fred_id": item.id,
            },
        )
    )
    session.execute(stmt)


def upsert_macro_observations(session: Session, points: list[MacroPoint]) -> int:
    if not points:
        return 0
    rows = [
        {"series_id": point.series_id, "date": point.date, "value": point.value} for point in points
    ]
    stmt = insert(MacroObservation).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["series_id", "date"],
        set_={"value": stmt.excluded.value},
    )
    session.execute(stmt)
    return len(rows)


def replace_macro_observations(session: Session, series_id: str, points: list[MacroPoint]) -> int:
    """Swap a series' stored points for this fetch (SEP: one release at a time)."""
    if not points:
        return 0
    session.execute(delete(MacroObservation).where(MacroObservation.series_id == series_id))
    return upsert_macro_observations(session, points)


def observation_count_for_series(session: Session, series_id: str) -> int:
    stmt = (
        select(func.count())
        .select_from(MacroObservation)
        .where(MacroObservation.series_id == series_id)
    )
    return int(session.execute(stmt).scalar_one())


@dataclass(frozen=True)
class LiveMacroRow:
    series_id: str
    last: Decimal | None
    prev: Decimal | None
    last_date: date | None


def live_macro_rows(session: Session) -> list[LiveMacroRow]:
    ranked = (
        select(
            MacroObservation.series_id,
            MacroObservation.value,
            MacroObservation.date,
            func.row_number()
            .over(
                partition_by=MacroObservation.series_id,
                order_by=MacroObservation.date.desc(),
            )
            .label("rn"),
        )
    ).subquery()
    last_obs = select(ranked).where(ranked.c.rn == 1).subquery()
    prev_obs = select(ranked).where(ranked.c.rn == 2).subquery()
    stmt = select(
        last_obs.c.series_id,
        last_obs.c.value,
        prev_obs.c.value,
        last_obs.c.date,
    ).outerjoin(prev_obs, prev_obs.c.series_id == last_obs.c.series_id)
    return [
        LiveMacroRow(
            series_id=series_id,
            last=last,
            prev=prev,
            last_date=last_date,
        )
        for series_id, last, prev, last_date in session.execute(stmt)
    ]


def macro_observations(
    session: Session,
    series_id: str,
    *,
    start: date | None = None,
) -> list[tuple[date, Decimal]]:
    stmt = select(MacroObservation.date, MacroObservation.value).where(
        MacroObservation.series_id == series_id
    )
    if start is not None:
        stmt = stmt.where(MacroObservation.date >= start)
    stmt = stmt.order_by(MacroObservation.date)
    return [(day, value) for day, value in session.execute(stmt)]


def load_macro_points(
    session: Session,
    series_id: str,
    start: date,
    end: date,
) -> list[tuple[date, Decimal]]:
    """Load macro series points for regime classification and analytics."""
    stmt = (
        select(MacroObservation.date, MacroObservation.value)
        .where(
            MacroObservation.series_id == series_id,
            MacroObservation.date >= start,
            MacroObservation.date <= end,
        )
        .order_by(MacroObservation.date)
    )
    return [(day, value) for day, value in session.execute(stmt)]


def closes_for_tickers(
    session: Session,
    tickers: Sequence[str],
    *,
    start: date | None = None,
) -> dict[str, list[tuple[date, Decimal]]]:
    if not tickers:
        return {}
    stmt = (
        select(Instrument.ticker, BarDaily.date, BarDaily.close)
        .join(BarDaily, BarDaily.instrument_id == Instrument.id)
        .where(Instrument.ticker.in_(list(tickers)))
    )
    if start is not None:
        stmt = stmt.where(BarDaily.date >= start)
    stmt = stmt.order_by(Instrument.ticker, BarDaily.date)
    out: dict[str, list[tuple[date, Decimal]]] = {ticker: [] for ticker in tickers}
    for ticker, day, close in session.execute(stmt):
        out.setdefault(ticker, []).append((day, close))
    return out


def upsert_odds(session: Session, point: OddsPoint) -> None:
    if not point.slot:
        raise ValueError("odds slot is required")
    stmt = (
        insert(OddsSnapshot)
        .values(
            source=point.source,
            slot=point.slot,
            slug=point.slug,
            as_of=point.as_of,
            question=point.question,
            implied_yes=point.implied_yes,
            liquidity=point.liquidity,
            raw=point.raw,
        )
        .on_conflict_do_update(
            index_elements=[OddsSnapshot.source, OddsSnapshot.slot],
            set_={
                "slug": point.slug,
                "as_of": point.as_of,
                "question": point.question,
                "implied_yes": point.implied_yes,
                "liquidity": point.liquidity,
                "raw": point.raw,
            },
        )
    )
    session.execute(stmt)


def latest_odds(session: Session, source: str = "polymarket") -> list[OddsSnapshot]:
    stmt = select(OddsSnapshot).where(OddsSnapshot.source == source).order_by(OddsSnapshot.slot)
    return list(session.execute(stmt).scalars())


def upsert_rrg_points(
    session: Session,
    rows: Sequence[dict[str, object]],
) -> int:
    if not rows:
        return 0
    stmt = insert(RrgPoint).values(list(rows))
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "as_of"],
        set_={
            "rs_ratio": stmt.excluded.rs_ratio,
            "rs_momentum": stmt.excluded.rs_momentum,
            "quadrant": stmt.excluded.quadrant,
        },
    )
    session.execute(stmt)
    return len(rows)


def upsert_return_stats(
    session: Session,
    rows: Sequence[dict[str, object]],
) -> int:
    if not rows:
        return 0
    stmt = insert(ReturnStats).values(list(rows))
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "as_of"],
        set_={
            "ret_1w": stmt.excluded.ret_1w,
            "ret_1m": stmt.excluded.ret_1m,
            "ret_3m": stmt.excluded.ret_3m,
            "ret_1y": stmt.excluded.ret_1y,
            "indexed": stmt.excluded.indexed,
        },
    )
    session.execute(stmt)
    return len(rows)


def latest_rrg_points(
    session: Session,
    before: date | None = None,
) -> list[tuple[Instrument, RrgPoint]]:
    latest = select(
        RrgPoint.instrument_id,
        func.max(RrgPoint.as_of).label("as_of"),
    )
    if before is not None:
        latest = latest.where(RrgPoint.as_of <= before)
    latest = latest.group_by(RrgPoint.instrument_id).subquery()
    stmt = (
        select(Instrument, RrgPoint)
        .join(RrgPoint, RrgPoint.instrument_id == Instrument.id)
        .join(
            latest,
            (RrgPoint.instrument_id == latest.c.instrument_id) & (RrgPoint.as_of == latest.c.as_of),
        )
        .order_by(Instrument.ticker)
    )
    return list(session.execute(stmt).all())


def rrg_trails(
    session: Session,
    instrument_ids: Sequence[int],
    *,
    as_of: date,
    limit: int,
) -> dict[int, list[RrgPoint]]:
    if not instrument_ids:
        return {}
    stmt = (
        select(RrgPoint)
        .where(
            RrgPoint.instrument_id.in_(list(instrument_ids)),
            RrgPoint.as_of <= as_of,
        )
        .order_by(RrgPoint.instrument_id, RrgPoint.as_of)
    )
    grouped: dict[int, list[RrgPoint]] = {}
    for point in session.execute(stmt).scalars():
        grouped.setdefault(point.instrument_id, []).append(point)
    return {iid: points[-limit:] for iid, points in grouped.items()}


def latest_return_stats(session: Session, before: date | None = None) -> dict[int, ReturnStats]:
    stmt = select(ReturnStats)
    if before is not None:
        stmt = stmt.where(ReturnStats.as_of <= before)
    best: dict[int, ReturnStats] = {}
    for row in session.execute(stmt).scalars():
        current = best.get(row.instrument_id)
        if current is None or row.as_of > current.as_of:
            best[row.instrument_id] = row
    return best


def upsert_news(session: Session, headlines: Sequence[NewsHeadline]) -> int:
    if not headlines:
        return 0
    rows = [
        {
            "guid": item.guid,
            "title": item.title,
            "url": item.url,
            "publisher": item.publisher,
            "published_at": item.published_at,
            "category": item.category,
            "query": item.query,
            "summary": item.summary,
        }
        for item in headlines
    ]
    stmt = insert(NewsItem).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["guid"],
        set_={
            "title": stmt.excluded.title,
            "url": stmt.excluded.url,
            "publisher": stmt.excluded.publisher,
            "published_at": stmt.excluded.published_at,
            "category": stmt.excluded.category,
            "query": stmt.excluded.query,
            "summary": func.coalesce(stmt.excluded.summary, NewsItem.summary),
        },
    )
    session.execute(stmt)
    return len(rows)


NEWS_WINDOW_ROWS = 5000


def news_since(session: Session, *, since: datetime) -> list[NewsItem]:
    """Every stored headline in the window, newest first; selection is `analytics/news_rank`."""
    stmt = (
        select(NewsItem)
        .where(NewsItem.published_at >= since)
        .order_by(NewsItem.published_at.desc())
        .limit(NEWS_WINDOW_ROWS)
    )
    return list(session.execute(stmt).scalars())


_POLICY_UPSERT_CHUNK = 25


def policy_excerpts(session: Session, guids: Sequence[str]) -> dict[str, str]:
    if not guids:
        return {}
    stmt = select(PolicyItem.guid, PolicyItem.excerpt).where(PolicyItem.guid.in_(list(guids)))
    return {guid: excerpt for guid, excerpt in session.execute(stmt) if excerpt}


def upsert_policy_items(session: Session, docs: Sequence[PolicyDoc]) -> int:
    if not docs:
        return 0
    rows = [
        {
            "guid": item.guid,
            "published_at": item.published_at,
            "title": item.title,
            "url": item.url,
            "kind": item.kind,
            "speaker": item.speaker,
            "excerpt": item.excerpt,
            "source": item.source,
        }
        for item in docs
    ]
    for start in range(0, len(rows), _POLICY_UPSERT_CHUNK):
        chunk = rows[start : start + _POLICY_UPSERT_CHUNK]
        stmt = insert(PolicyItem).values(chunk)
        stmt = stmt.on_conflict_do_update(
            index_elements=["guid"],
            set_={
                "published_at": stmt.excluded.published_at,
                "title": stmt.excluded.title,
                "url": stmt.excluded.url,
                "kind": stmt.excluded.kind,
                "speaker": stmt.excluded.speaker,
                "excerpt": stmt.excluded.excerpt,
                "source": stmt.excluded.source,
            },
        )
        session.execute(stmt)
    return len(rows)


def latest_policy_items(
    session: Session,
    *,
    since: datetime | None = None,
    limit: int = 8,
    kind: str | None = None,
    until: datetime | None = None,
) -> list[PolicyItem]:
    stmt = select(PolicyItem)
    if since is not None:
        stmt = stmt.where(PolicyItem.published_at >= since)
    if until is not None:
        stmt = stmt.where(PolicyItem.published_at < until)
    if kind is not None:
        stmt = stmt.where(PolicyItem.kind == kind)
    stmt = stmt.order_by(PolicyItem.published_at.desc()).limit(limit)
    return list(session.execute(stmt).scalars())


def upsert_events(session: Session, events: Sequence[CalendarEvent]) -> int:
    if not events:
        return 0
    rows = [
        {
            "slug": item.slug,
            "date": item.date,
            "title": item.title,
            "kind": item.kind,
            "source": item.source,
            "ticker": item.ticker,
            "extra": item.extra,
        }
        for item in events
    ]
    stmt = insert(EventItem).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["slug"],
        set_={
            "date": stmt.excluded.date,
            "title": stmt.excluded.title,
            "kind": stmt.excluded.kind,
            "source": stmt.excluded.source,
            "ticker": stmt.excluded.ticker,
            "extra": stmt.excluded.extra,
        },
    )
    session.execute(stmt)
    return len(rows)


def delete_dropped_events(
    session: Session, *, source: str, keep: Iterable[str], since: date
) -> list[str]:
    """Remove events from `since` on that their source no longer lists (moved or cancelled)."""
    stmt = (
        delete(EventItem)
        .where(
            EventItem.source == source,
            EventItem.date >= since,
            EventItem.slug.not_in(list(keep)),
        )
        .returning(EventItem.slug)
    )
    return sorted(session.scalars(stmt))


def upcoming_events(
    session: Session,
    *,
    start: date,
    end: date,
) -> list[EventItem]:
    stmt = (
        select(EventItem)
        .where(EventItem.date >= start, EventItem.date <= end)
        .order_by(EventItem.date, EventItem.slug)
    )
    return list(session.execute(stmt).scalars())


def event_count_for_source(session: Session, source: str) -> int:
    stmt = select(func.count()).select_from(EventItem).where(EventItem.source == source)
    return int(session.execute(stmt).scalar_one())


def upsert_evidence_pack(
    session: Session,
    *,
    as_of: date,
    pack: dict[str, Any],
    digest: str,
) -> EvidencePack:
    stmt = (
        insert(EvidencePack)
        .values(as_of=as_of, pack=pack, hash=digest, created_at=func.now())
        .on_conflict_do_update(
            index_elements=["as_of"],
            set_={"pack": pack, "hash": digest, "created_at": func.now()},
        )
        .returning(EvidencePack)
    )
    return session.scalars(stmt).one()


def latest_evidence_pack(session: Session, as_of: date | None = None) -> EvidencePack | None:
    stmt = select(EvidencePack)
    if as_of is not None:
        stmt = stmt.where(EvidencePack.as_of == as_of)
    stmt = stmt.order_by(EvidencePack.as_of.desc())
    return session.execute(stmt).scalars().first()


def upsert_outlook_report(
    session: Session,
    *,
    as_of: date,
    model: str,
    prompt_version: str,
    body_md: str,
    body_json: dict[str, Any],
    pack_id: int | None,
    status: str,
) -> OutlookReport:
    stmt = (
        insert(OutlookReport)
        .values(
            as_of=as_of,
            model=model,
            prompt_version=prompt_version,
            body_md=body_md,
            body_json=body_json,
            pack_id=pack_id,
            status=status,
            created_at=func.now(),
        )
        .on_conflict_do_update(
            index_elements=["as_of"],
            set_={
                "model": model,
                "prompt_version": prompt_version,
                "body_md": body_md,
                "body_json": body_json,
                "pack_id": pack_id,
                "status": status,
                "created_at": func.now(),
            },
        )
        .returning(OutlookReport)
    )
    return session.scalars(stmt).one()


def latest_outlook_report(session: Session, as_of: date | None = None) -> OutlookReport | None:
    stmt = select(OutlookReport)
    if as_of is not None:
        stmt = stmt.where(OutlookReport.as_of == as_of)
    stmt = stmt.order_by(OutlookReport.as_of.desc())
    return session.execute(stmt).scalars().first()


def latest_regime(session: Session, as_of: date | None = None) -> RegimeSnapshot | None:
    stmt = select(RegimeSnapshot)
    if as_of is not None:
        stmt = stmt.where(RegimeSnapshot.as_of <= as_of)
    stmt = stmt.order_by(RegimeSnapshot.as_of.desc())
    return session.execute(stmt).scalars().first()


def replace_membership(session: Session, universe_id: int, instrument_ids: Sequence[int]) -> int:
    wanted = set(instrument_ids)
    existing = list(
        session.execute(
            select(UniverseMember).where(UniverseMember.universe_id == universe_id)
        ).scalars()
    )
    removed = 0
    for row in existing:
        if row.instrument_id not in wanted:
            session.delete(row)
            removed += 1
    for instrument_id in wanted:
        ensure_membership(session, universe_id, instrument_id)
    return len(wanted)


TTM_SOURCES = ("sec", "yahoo")


def upsert_metric_ttm(
    session: Session, instrument_id: int, item: TtmSnapshot, *, source: str = "sec"
) -> None:
    if source not in TTM_SOURCES:
        raise ValueError(f"unknown metric_ttm source {source!r}")
    stmt = insert(MetricTtm).values(
        instrument_id=instrument_id,
        as_of=item.as_of,
        revenue=item.revenue,
        ebitda=item.ebitda,
        fcf=item.fcf,
        cfo=item.cfo,
        capex=item.capex,
        ebit=item.ebit,
        interest_expense=item.interest_expense,
        net_debt=item.net_debt,
        shares=item.shares,
        current_liabilities=item.current_liabilities,
        total_liabilities=item.total_liabilities,
        deferred_revenue_current=item.deferred_revenue_current,
        net_income=item.net_income,
        equity=item.equity,
        source=source,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "as_of"],
        set_={
            "revenue": stmt.excluded.revenue,
            "ebitda": stmt.excluded.ebitda,
            "fcf": stmt.excluded.fcf,
            "cfo": stmt.excluded.cfo,
            "capex": stmt.excluded.capex,
            "ebit": stmt.excluded.ebit,
            "interest_expense": stmt.excluded.interest_expense,
            "net_debt": stmt.excluded.net_debt,
            "shares": stmt.excluded.shares,
            "current_liabilities": stmt.excluded.current_liabilities,
            "total_liabilities": stmt.excluded.total_liabilities,
            "deferred_revenue_current": stmt.excluded.deferred_revenue_current,
            "net_income": stmt.excluded.net_income,
            "equity": stmt.excluded.equity,
            "source": stmt.excluded.source,
        },
    )
    session.execute(stmt)


def latest_ttm_as_of(session: Session, instrument_id: int, *, source: str) -> date | None:
    """Newest TTM period stored for one name from one source."""
    return session.execute(
        select(func.max(MetricTtm.as_of)).where(
            MetricTtm.instrument_id == instrument_id, MetricTtm.source == source
        )
    ).scalar_one_or_none()


def facts_asked_directly_since(session: Session, since: datetime) -> frozenset[str]:
    """Tickers whose SEC facts came from per-company answers since then, failed runs included."""
    rows = session.scalars(
        select(JobRun.extra["direct"]).where(
            JobRun.job_name == "ingest_sec",
            JobRun.finished_at >= since,
            JobRun.extra.has_key("direct"),
        )
    )
    return frozenset(ticker for names in rows for ticker in names)


def set_instrument_cik(session: Session, instrument_id: int, cik: str) -> None:
    """Fill a missing CIK (watchlist / curated names added without one). Never overwrites."""
    session.execute(
        update(Instrument)
        .where(Instrument.id == instrument_id, Instrument.cik.is_(None))
        .values(cik=cik, updated_at=func.now())
    )


def prune_metric_ttm(
    session: Session, instrument_id: int, keep: set[date], *, source: str = "sec"
) -> int:
    """Drop one source's TTM rows its parser no longer produces. Other sources stay."""
    stmt = delete(MetricTtm).where(
        MetricTtm.instrument_id == instrument_id, MetricTtm.source == source
    )
    if keep:
        stmt = stmt.where(MetricTtm.as_of.not_in(keep))
    return session.execute(stmt).rowcount or 0


# Days between two consecutive quarter ends.
QUARTER_GAP = (80, 120)
QUARTER_LENGTH = 91


def replace_metric_quarters(
    session: Session, instrument_id: int, items: Sequence[QuarterVersion], *, source: str = "sec"
) -> int:
    """Rewrite one source's quarter versions for one name: the parser replays every filing."""
    session.execute(
        delete(MetricQuarter).where(
            MetricQuarter.instrument_id == instrument_id, MetricQuarter.source == source
        )
    )
    if items:
        rows = [
            {"instrument_id": instrument_id, "source": source, **item.model_dump(exclude={"cik"})}
            for item in items
        ]
        session.execute(insert(MetricQuarter).values(rows))
    return len(items)


VENDOR_QUARTER_FIELDS = ("revenue", "gross_profit", "ebit", "cfo", "capex")


def add_vendor_quarters(
    session: Session, instrument_id: int, items: Sequence[QuarterlyStatement], *, seen_on: date
) -> int:
    """Add Yahoo quarters that are new or changed. Never deletes: Yahoo only serves about five.

    A line Yahoo stops sending keeps its last value.
    """
    known = {
        row.period_end: row
        for row in session.scalars(
            select(MetricQuarter)
            .where(MetricQuarter.instrument_id == instrument_id, MetricQuarter.source == "yahoo")
            .order_by(MetricQuarter.filed_at)
        )
    }
    written = 0
    for item in items:
        sent = {
            "revenue": item.revenue,
            "gross_profit": item.gross_profit,
            "ebit": item.operating_income,
            "cfo": item.cfo,
            "capex": item.capex,
        }
        before = known.get(item.period_end)
        stored = {name: getattr(before, name, None) for name in VENDOR_QUARTER_FIELDS}
        values = {
            name: stored[name] if value is None else value.quantize(Decimal("0.01"))
            for name, value in sent.items()
        }
        if values["revenue"] is None or values == stored:
            continue
        stmt = insert(MetricQuarter).values(
            instrument_id=instrument_id,
            period_end=item.period_end,
            filed_at=seen_on,
            source="yahoo",
            **values,
        )
        session.execute(
            stmt.on_conflict_do_update(
                index_elements=["instrument_id", "period_end", "filed_at"], set_=values
            )
        )
        written += 1
    return written


def quarters_known_on(session: Session, instrument_id: int, day: date) -> list[MetricQuarter]:
    """Quarters as a reader knew them on `day`, oldest first and without overlaps."""
    stmt = (
        select(MetricQuarter)
        .where(MetricQuarter.instrument_id == instrument_id, MetricQuarter.filed_at <= day)
        .distinct(MetricQuarter.period_end)
        .order_by(MetricQuarter.period_end, MetricQuarter.filed_at.desc())
    )
    return quarter_chain(list(session.scalars(stmt)))


def quarter_chain(rows: Sequence[MetricQuarter]) -> list[MetricQuarter]:
    """One quarter about every three months, walked back from the newest.

    A filer that moves its fiscal year (FERG) refiles the past on the new calendar, so two
    overlapping sets are stored; summing them would count the same months twice.
    """
    if not rows:
        return []
    left = sorted(rows, key=lambda row: row.period_end)
    chain = [left.pop()]
    while left:
        gap = {row.period_end: (chain[-1].period_end - row.period_end).days for row in left}
        near = [row for row in left if QUARTER_GAP[0] <= gap[row.period_end] <= QUARTER_GAP[1]]
        older = [row for row in left if gap[row.period_end] > QUARTER_GAP[1]]
        if near:
            chain.append(min(near, key=lambda row: abs(gap[row.period_end] - QUARTER_LENGTH)))
        elif older:
            chain.append(older[-1])
        else:
            break
        left = [row for row in left if row.period_end < chain[-1].period_end]
    return chain[::-1]


def quarter_versions(
    session: Session, instrument_ids: Sequence[int], *, source: str
) -> dict[int, list[MetricQuarter]]:
    """Every stored version of every quarter, for readers that replay past days."""
    stmt = select(MetricQuarter).where(
        MetricQuarter.instrument_id.in_(list(instrument_ids)), MetricQuarter.source == source
    )
    out: dict[int, list[MetricQuarter]] = {}
    for row in session.scalars(stmt):
        out.setdefault(row.instrument_id, []).append(row)
    return out


BarColumns = tuple[list[date], list[float], list[float], list[int]]


def bar_series(session: Session, instrument_ids: Sequence[int]) -> dict[int, BarColumns]:
    """All stored bars as columns per name (date, close, adjusted close, volume), oldest first."""

    def column(value: Any) -> Any:
        return func.array_agg(aggregate_order_by(value, BarDaily.date))

    stmt = (
        select(
            BarDaily.instrument_id,
            column(BarDaily.date),
            column(cast(BarDaily.close, Float(53))),
            column(cast(BarDaily.adj_close, Float(53))),
            column(BarDaily.volume),
        )
        .where(BarDaily.instrument_id.in_(list(instrument_ids)))
        .group_by(BarDaily.instrument_id)
    )
    return {row[0]: (row[1], row[2], row[3], row[4]) for row in session.execute(stmt)}


def replace_strategy_signals(
    session: Session,
    strategy: str,
    version: int,
    as_of: date,
    found: dict[int, list[dict[str, Any]]],
    *,
    rules_hash: str,
) -> None:
    """Rewrite one day of one strategy; earlier days are the forward record and stay."""
    session.execute(
        delete(StrategySignal).where(
            StrategySignal.strategy == strategy,
            StrategySignal.version == version,
            StrategySignal.as_of == as_of,
        )
    )
    session.add_all(
        StrategySignal(
            strategy=strategy,
            version=version,
            as_of=as_of,
            instrument_id=instrument_id,
            rules_hash=rules_hash,
            checks=checks,
        )
        for instrument_id, checks in found.items()
    )


def strategy_rules_hashes(session: Session, strategy: str, version: int) -> set[str]:
    stmt = select(StrategySignal.rules_hash).where(
        StrategySignal.strategy == strategy, StrategySignal.version == version
    )
    return set(session.scalars(stmt.distinct()))


def last_full_price_run(
    session: Session, universe: str, *, bars_per_name: int
) -> datetime | None:
    """Start of the newest run that refreshed the bars of a whole universe."""
    # `rows_written` counts members in `build_small_caps` and bars in `ingest_yahoo`. A run for a
    # few tickers, or one cut short by a 429, does not refresh the rest.
    if universe == "small_cap":
        source, rows_per_name = (JobRun.job_name == "build_small_caps",), 0.8
    else:
        source = (JobRun.job_name == "ingest_yahoo", JobRun.extra["universe"].astext == universe)
        rows_per_name = bars_per_name
    enough = rows_per_name * universe_size(session, universe)
    return session.scalar(
        select(func.max(JobRun.started_at)).where(
            *source, JobRun.status == "ok", JobRun.rows_written >= enough
        )
    )


def strategy_validation(
    session: Session, strategy: str, version: int, sample: str
) -> StrategyValidation | None:
    return session.get(StrategyValidation, (strategy, version, sample))


def save_strategy_validation(
    session: Session,
    strategy: str,
    version: int,
    sample: str,
    rules: dict[str, Any],
    report: dict[str, Any],
) -> None:
    """The development report can be redone. A second holdout read fails on the key."""
    values = {"rules": rules, "report": report, "read_at": datetime.now(UTC)}
    stmt = insert(StrategyValidation).values(
        strategy=strategy, version=version, sample=sample, **values
    )
    if sample == "development":
        stmt = stmt.on_conflict_do_update(
            index_elements=["strategy", "version", "sample"], set_=values
        )
    session.execute(stmt)


def upsert_metric_fy(session: Session, instrument_id: int, item: FySnapshot) -> None:
    stmt = insert(MetricFy).values(
        instrument_id=instrument_id,
        as_of=item.as_of,
        fiscal_year=item.fiscal_year,
        revenue=item.revenue,
        net_income=item.net_income,
        cfo=item.cfo,
        gross_profit=item.gross_profit,
        ebit=item.ebit,
        total_assets=item.total_assets,
        current_assets=item.current_assets,
        current_liabilities=item.current_liabilities,
        long_term_debt=item.long_term_debt,
        total_liabilities=item.total_liabilities,
        retained_earnings=item.retained_earnings,
        equity=item.equity,
        shares=item.shares,
        source="sec",
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "as_of"],
        set_={
            "fiscal_year": stmt.excluded.fiscal_year,
            "revenue": stmt.excluded.revenue,
            "net_income": stmt.excluded.net_income,
            "cfo": stmt.excluded.cfo,
            "gross_profit": stmt.excluded.gross_profit,
            "ebit": stmt.excluded.ebit,
            "total_assets": stmt.excluded.total_assets,
            "current_assets": stmt.excluded.current_assets,
            "current_liabilities": stmt.excluded.current_liabilities,
            "long_term_debt": stmt.excluded.long_term_debt,
            "total_liabilities": stmt.excluded.total_liabilities,
            "retained_earnings": stmt.excluded.retained_earnings,
            "equity": stmt.excluded.equity,
            "shares": stmt.excluded.shares,
            "source": stmt.excluded.source,
        },
    )
    session.execute(stmt)


def metric_fy_history(session: Session, instrument_ids: Sequence[int]) -> dict[int, list[MetricFy]]:
    if not instrument_ids:
        return {}
    stmt = (
        select(MetricFy)
        .where(MetricFy.instrument_id.in_(list(instrument_ids)))
        .order_by(MetricFy.instrument_id, MetricFy.as_of)
    )
    out: dict[int, list[MetricFy]] = {int(item): [] for item in instrument_ids}
    for row in session.execute(stmt).scalars():
        out.setdefault(row.instrument_id, []).append(row)
    return out


def latest_metric_ttm(
    session: Session, universe: str = "valuation"
) -> list[tuple[Instrument, MetricTtm]]:
    ranked = (
        select(
            MetricTtm.instrument_id,
            func.max(MetricTtm.as_of).label("as_of"),
        )
        .group_by(MetricTtm.instrument_id)
        .subquery()
    )
    stmt = (
        select(Instrument, MetricTtm)
        .join(UniverseMember, UniverseMember.instrument_id == Instrument.id)
        .join(Universe, Universe.id == UniverseMember.universe_id)
        .join(MetricTtm, MetricTtm.instrument_id == Instrument.id)
        .join(
            ranked,
            (MetricTtm.instrument_id == ranked.c.instrument_id)
            & (MetricTtm.as_of == ranked.c.as_of),
        )
        .where(Universe.name == universe, Instrument.is_active.is_(True))
        .order_by(MetricTtm.revenue.desc(), Instrument.ticker)
    )
    return list(session.execute(stmt).all())


def metric_ttm_history(
    session: Session, instrument_ids: Sequence[int]
) -> dict[int, list[MetricTtm]]:
    if not instrument_ids:
        return {}
    stmt = (
        select(MetricTtm)
        .where(MetricTtm.instrument_id.in_(list(instrument_ids)))
        .order_by(MetricTtm.instrument_id, MetricTtm.as_of)
    )
    out: dict[int, list[MetricTtm]] = {int(item): [] for item in instrument_ids}
    for row in session.execute(stmt).scalars():
        out.setdefault(row.instrument_id, []).append(row)
    return out


def closes_for_instrument_ids(
    session: Session,
    instrument_ids: Sequence[int],
    *,
    start: date | None = None,
) -> dict[int, list[tuple[date, Decimal]]]:
    if not instrument_ids:
        return {}
    stmt = select(BarDaily.instrument_id, BarDaily.date, BarDaily.close).where(
        BarDaily.instrument_id.in_(list(instrument_ids))
    )
    if start is not None:
        stmt = stmt.where(BarDaily.date >= start)
    stmt = stmt.order_by(BarDaily.instrument_id, BarDaily.date)
    out: dict[int, list[tuple[date, Decimal]]] = {int(item): [] for item in instrument_ids}
    for instrument_id, day, close in session.execute(stmt):
        out.setdefault(instrument_id, []).append((day, close))
    return out


def adj_closes_for_instrument_ids(
    session: Session,
    instrument_ids: Sequence[int],
    *,
    start: date | None = None,
) -> dict[int, list[tuple[date, Decimal]]]:
    if not instrument_ids:
        return {}
    stmt = select(BarDaily.instrument_id, BarDaily.date, BarDaily.adj_close).where(
        BarDaily.instrument_id.in_(list(instrument_ids))
    )
    if start is not None:
        stmt = stmt.where(BarDaily.date >= start)
    stmt = stmt.order_by(BarDaily.instrument_id, BarDaily.date)
    out: dict[int, list[tuple[date, Decimal]]] = {int(item): [] for item in instrument_ids}
    for instrument_id, day, close in session.execute(stmt):
        out.setdefault(instrument_id, []).append((day, close))
    return out


def upsert_risk_stats(session: Session, rows: Sequence[dict[str, object]]) -> int:
    if not rows:
        return 0
    written = 0
    for start in range(0, len(rows), 500):
        chunk = list(rows[start : start + 500])
        stmt = insert(RiskStats).values(chunk)
        columns = [key for key in chunk[0] if key not in ("instrument_id", "as_of")]
        stmt = stmt.on_conflict_do_update(
            index_elements=["instrument_id", "as_of"],
            set_={key: getattr(stmt.excluded, key) for key in columns},
        )
        session.execute(stmt)
        written += len(chunk)
    return written


def latest_risk_stats(session: Session, instrument_ids: Sequence[int]) -> dict[int, RiskStats]:
    if not instrument_ids:
        return {}
    latest = (
        select(RiskStats.instrument_id, func.max(RiskStats.as_of).label("as_of"))
        .where(RiskStats.instrument_id.in_(list(instrument_ids)))
        .group_by(RiskStats.instrument_id)
        .subquery()
    )
    stmt = select(RiskStats).join(
        latest,
        (RiskStats.instrument_id == latest.c.instrument_id) & (RiskStats.as_of == latest.c.as_of),
    )
    return {item.instrument_id: item for item in session.scalars(stmt)}


def upsert_valuation_daily(session: Session, rows: Sequence[dict[str, object]]) -> int:
    if not rows:
        return 0
    stmt = insert(ValuationDaily).values(list(rows))
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "as_of"],
        set_={
            "ev": stmt.excluded.ev,
            "ebitda": stmt.excluded.ebitda,
            "ev_ebitda": stmt.excluded.ev_ebitda,
            "pctile_5y": stmt.excluded.pctile_5y,
            "ebitda_growth_1y": stmt.excluded.ebitda_growth_1y,
            "multiple_change_1y": stmt.excluded.multiple_change_1y,
            "comparable": stmt.excluded.comparable,
            "sample_size": stmt.excluded.sample_size,
        },
    )
    session.execute(stmt)
    return len(rows)


def latest_metric_ttm_map(
    session: Session, instrument_ids: Sequence[int], as_of: date | None = None
) -> dict[int, MetricTtm]:
    if not instrument_ids:
        return {}
    filters = [MetricTtm.instrument_id.in_(list(instrument_ids))]
    if as_of is not None:
        filters.append(MetricTtm.as_of <= as_of)
    ranked = (
        select(
            MetricTtm.instrument_id,
            func.max(MetricTtm.as_of).label("as_of"),
        )
        .where(*filters)
        .group_by(MetricTtm.instrument_id)
        .subquery()
    )
    stmt = select(MetricTtm).join(
        ranked,
        (MetricTtm.instrument_id == ranked.c.instrument_id) & (MetricTtm.as_of == ranked.c.as_of),
    )
    return {int(row.instrument_id): row for row in session.execute(stmt).scalars()}


def latest_metric_fy_map(
    session: Session, instrument_ids: Sequence[int], as_of: date | None = None
) -> dict[int, MetricFy]:
    if not instrument_ids:
        return {}
    filters = [MetricFy.instrument_id.in_(list(instrument_ids))]
    if as_of is not None:
        filters.append(MetricFy.as_of <= as_of)
    ranked = (
        select(
            MetricFy.instrument_id,
            func.max(MetricFy.as_of).label("as_of"),
        )
        .where(*filters)
        .group_by(MetricFy.instrument_id)
        .subquery()
    )
    stmt = select(MetricFy).join(
        ranked,
        (MetricFy.instrument_id == ranked.c.instrument_id) & (MetricFy.as_of == ranked.c.as_of),
    )
    return {int(row.instrument_id): row for row in session.execute(stmt).scalars()}


def latest_valuation_rows(
    session: Session, universe: str = "valuation"
) -> list[tuple[Instrument, MetricTtm, ValuationDaily]]:
    metric_as_of = (
        select(
            MetricTtm.instrument_id,
            func.max(MetricTtm.as_of).label("as_of"),
        )
        .group_by(MetricTtm.instrument_id)
        .subquery()
    )
    value_as_of = (
        select(
            ValuationDaily.instrument_id,
            func.max(ValuationDaily.as_of).label("as_of"),
        )
        .group_by(ValuationDaily.instrument_id)
        .subquery()
    )
    stmt = (
        select(Instrument, MetricTtm, ValuationDaily)
        .join(UniverseMember, UniverseMember.instrument_id == Instrument.id)
        .join(Universe, Universe.id == UniverseMember.universe_id)
        .join(MetricTtm, MetricTtm.instrument_id == Instrument.id)
        .join(
            metric_as_of,
            (MetricTtm.instrument_id == metric_as_of.c.instrument_id)
            & (MetricTtm.as_of == metric_as_of.c.as_of),
        )
        .join(ValuationDaily, ValuationDaily.instrument_id == Instrument.id)
        .join(
            value_as_of,
            (ValuationDaily.instrument_id == value_as_of.c.instrument_id)
            & (ValuationDaily.as_of == value_as_of.c.as_of),
        )
        .where(Universe.name == universe, Instrument.is_active.is_(True))
        .order_by(Instrument.ticker)
    )
    return list(session.execute(stmt).all())


def unvalued_members(
    session: Session, universe: str = "valuation"
) -> list[tuple[Instrument, MetricTtm]]:
    """Members with financials but no stored multiple, with their newest TTM row."""
    newest = (
        select(MetricTtm.instrument_id, func.max(MetricTtm.as_of).label("as_of"))
        .group_by(MetricTtm.instrument_id)
        .subquery()
    )
    stmt = (
        select(Instrument, MetricTtm)
        .join(UniverseMember, UniverseMember.instrument_id == Instrument.id)
        .join(Universe, Universe.id == UniverseMember.universe_id)
        .join(MetricTtm, MetricTtm.instrument_id == Instrument.id)
        .join(
            newest,
            (MetricTtm.instrument_id == newest.c.instrument_id)
            & (MetricTtm.as_of == newest.c.as_of),
        )
        .where(
            Universe.name == universe,
            Instrument.is_active.is_(True),
            ~select(ValuationDaily.instrument_id)
            .where(ValuationDaily.instrument_id == Instrument.id)
            .exists(),
        )
        .order_by(Instrument.ticker)
    )
    return list(session.execute(stmt).all())


def delete_valuation_daily(session: Session, instrument_ids: Iterable[int]) -> int:
    """Drop every stored multiple for names the last run could not value, so a row computed
    from inputs since found wrong (a stale share count) never stays the latest."""
    ids = list(instrument_ids)
    if not ids:
        return 0
    stmt = delete(ValuationDaily).where(ValuationDaily.instrument_id.in_(ids))
    return session.execute(stmt).rowcount or 0


def prune_opportunity_scores(session: Session, keep: set[int]) -> int:
    """Drop scores for names outside the current run so stale ranks never surface."""
    stmt = delete(OpportunityScore)
    if keep:
        stmt = stmt.where(OpportunityScore.instrument_id.not_in(keep))
    return session.execute(stmt).rowcount or 0


def upsert_opportunity_scores(session: Session, rows: Sequence[dict[str, object]]) -> int:
    if not rows:
        return 0
    stmt = insert(OpportunityScore).values(list(rows))
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "as_of"],
        set_={
            "rank": stmt.excluded.rank,
            "total": stmt.excluded.total,
            "cheap": stmt.excluded.cheap,
            "quality": stmt.excluded.quality,
            "change": stmt.excluded.change,
            "setup": stmt.excluded.setup,
            "insider": stmt.excluded.insider,
            "risk": stmt.excluded.risk,
            "trap": stmt.excluded.trap,
            "fcf_margin": stmt.excluded.fcf_margin,
            "ret_3m": stmt.excluded.ret_3m,
            "ret_12_1": stmt.excluded.ret_12_1,
        },
    )
    session.execute(stmt)
    return len(rows)


def replace_score_exclusions(session: Session, rows: Sequence[dict[str, object]]) -> int:
    """Exclusions of the current run only: a name that passes again drops off the list."""
    session.execute(delete(ScoreExclusion))
    if rows:
        session.execute(insert(ScoreExclusion).values(list(rows)))
    return len(rows)


def score_exclusion_map(session: Session) -> dict[int, ScoreExclusion]:
    """The current run's data-quality exclusions, keyed by instrument id."""
    return {row.instrument_id: row for row in session.scalars(select(ScoreExclusion))}


def upsert_quant_scores(session: Session, rows: Sequence[dict[str, object]]) -> int:
    if not rows:
        return 0
    stmt = insert(QuantScore).values(list(rows))
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "as_of"],
        set_={
            "fy_as_of": stmt.excluded.fy_as_of,
            "f_score": stmt.excluded.f_score,
            "z_score": stmt.excluded.z_score,
            "z_inapplicable": stmt.excluded.z_inapplicable,
            "market_cap": stmt.excluded.market_cap,
            "revenue_growth_yoy": stmt.excluded.revenue_growth_yoy,
            "fcf_yield": stmt.excluded.fcf_yield,
            "debt_to_equity": stmt.excluded.debt_to_equity,
            "is_gem_candidate": stmt.excluded.is_gem_candidate,
            "f_tests": stmt.excluded.f_tests,
            "z_components": stmt.excluded.z_components,
        },
    )
    session.execute(stmt)
    return len(rows)


def upsert_opportunity_memo(session: Session, row: dict[str, object]) -> None:
    stmt = insert(OpportunityMemoRow).values(row)
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "as_of"],
        set_={
            "rank": stmt.excluded.rank,
            "model": stmt.excluded.model,
            "prompt_version": stmt.excluded.prompt_version,
            "why_scored": stmt.excluded.why_scored,
            "what_10q_changed": stmt.excluded.what_10q_changed,
            "invalidation": stmt.excluded.invalidation,
            "caveats": stmt.excluded.caveats,
            "pack": stmt.excluded.pack,
            "status": stmt.excluded.status,
        },
    )
    session.execute(stmt)


def latest_opportunity_rows(
    session: Session, *, as_of: date | None = None
) -> list[tuple[Instrument, OpportunityScore, ValuationDaily, OpportunityMemoRow | None]]:
    score_as_of = (
        select(
            OpportunityScore.instrument_id,
            func.max(OpportunityScore.as_of).label("as_of"),
        )
        .group_by(OpportunityScore.instrument_id)
        .subquery()
    )
    value_as_of = (
        select(
            ValuationDaily.instrument_id,
            func.max(ValuationDaily.as_of).label("as_of"),
        )
        .group_by(ValuationDaily.instrument_id)
        .subquery()
    )
    stmt = (
        select(Instrument, OpportunityScore, ValuationDaily, OpportunityMemoRow)
        .join(OpportunityScore, OpportunityScore.instrument_id == Instrument.id)
        .join(
            score_as_of,
            (OpportunityScore.instrument_id == score_as_of.c.instrument_id)
            & (OpportunityScore.as_of == score_as_of.c.as_of),
        )
        .join(ValuationDaily, ValuationDaily.instrument_id == Instrument.id)
        .join(
            value_as_of,
            (ValuationDaily.instrument_id == value_as_of.c.instrument_id)
            & (ValuationDaily.as_of == value_as_of.c.as_of),
        )
        .outerjoin(
            OpportunityMemoRow,
            (OpportunityMemoRow.instrument_id == Instrument.id)
            & (OpportunityMemoRow.as_of == OpportunityScore.as_of),
        )
        .where(Instrument.is_active.is_(True))
        .order_by(OpportunityScore.rank, Instrument.ticker)
    )
    if as_of is not None:
        stmt = stmt.where(OpportunityScore.as_of == as_of)
    return list(session.execute(stmt).all())


def events_for_ticker(session: Session, ticker: str, *, limit: int = 3) -> list[EventItem]:
    stmt = (
        select(EventItem)
        .where(EventItem.ticker == ticker)
        .order_by(EventItem.date.desc())
        .limit(limit)
    )
    return list(session.execute(stmt).scalars())


def universes_for_instrument(session: Session, instrument_id: int) -> list[str]:
    stmt = (
        select(Universe.name)
        .join(UniverseMember, UniverseMember.universe_id == Universe.id)
        .where(UniverseMember.instrument_id == instrument_id)
        .order_by(Universe.name)
    )
    return list(session.execute(stmt).scalars())


def latest_valuation_map(
    session: Session, instrument_ids: Sequence[int]
) -> dict[int, ValuationDaily]:
    if not instrument_ids:
        return {}
    latest = (
        select(ValuationDaily.instrument_id, func.max(ValuationDaily.as_of).label("as_of"))
        .where(ValuationDaily.instrument_id.in_(list(instrument_ids)))
        .group_by(ValuationDaily.instrument_id)
        .subquery()
    )
    stmt = select(ValuationDaily).join(
        latest,
        (ValuationDaily.instrument_id == latest.c.instrument_id)
        & (ValuationDaily.as_of == latest.c.as_of),
    )
    return {item.instrument_id: item for item in session.scalars(stmt)}


def opportunity_score_map(
    session: Session, instrument_ids: Sequence[int]
) -> tuple[dict[int, OpportunityScore], int]:
    """Current score per name and how many names the current run ranked."""
    # Scores keep history per (name, as_of); the current run is one row per name.
    ranked = session.scalar(select(func.count(func.distinct(OpportunityScore.instrument_id)))) or 0
    if not instrument_ids:
        return {}, int(ranked)
    stmt = select(OpportunityScore).where(OpportunityScore.instrument_id.in_(list(instrument_ids)))
    out: dict[int, OpportunityScore] = {}
    for item in session.scalars(stmt):
        current = out.get(item.instrument_id)
        if current is None or item.as_of > current.as_of:
            out[item.instrument_id] = item
    return out, int(ranked)


def upcoming_events_for_ticker(
    session: Session, ticker: str, *, start: date, limit: int = 3
) -> list[EventItem]:
    stmt = (
        select(EventItem)
        .where(EventItem.ticker == ticker, EventItem.date >= start)
        .order_by(EventItem.date)
        .limit(limit)
    )
    return list(session.execute(stmt).scalars())


def news_for_name(
    session: Session, ticker: str, name_hint: str | None, *, limit: int = 8
) -> list[NewsItem]:
    """Finnhub company rows (`query` = ticker) plus headlines that name the company."""
    match = NewsItem.query == ticker
    if name_hint:
        match = or_(match, NewsItem.title.ilike(f"%{name_hint}%"))
    stmt = select(NewsItem).where(match).order_by(NewsItem.published_at.desc()).limit(limit)
    return list(session.execute(stmt).scalars())


def upsert_credit_implied(session: Session, rows: Sequence[dict[str, object]]) -> int:
    if not rows:
        return 0
    for start in range(0, len(rows), 500):
        chunk = list(rows[start : start + 500])
        stmt = insert(CreditImplied).values(chunk)
        columns = [key for key in chunk[0] if key not in ("instrument_id", "as_of")]
        stmt = stmt.on_conflict_do_update(
            index_elements=["instrument_id", "as_of"],
            set_={key: getattr(stmt.excluded, key) for key in columns},
        )
        session.execute(stmt)
    return len(rows)


def replace_credit_anchors(session: Session, as_of: date, rows: Sequence[dict[str, object]]) -> int:
    """One ladder per day: a re-run with a new calibration replaces it."""
    session.execute(delete(CreditAnchor).where(CreditAnchor.as_of == as_of))
    if rows:
        session.execute(insert(CreditAnchor).values([{"as_of": as_of, **row} for row in rows]))
    return len(rows)


def latest_credit_implied(
    session: Session, instrument_ids: Sequence[int]
) -> dict[int, CreditImplied]:
    if not instrument_ids:
        return {}
    latest = (
        select(CreditImplied.instrument_id, func.max(CreditImplied.as_of).label("as_of"))
        .where(CreditImplied.instrument_id.in_(list(instrument_ids)))
        .group_by(CreditImplied.instrument_id)
        .subquery()
    )
    stmt = select(CreditImplied).join(
        latest,
        (CreditImplied.instrument_id == latest.c.instrument_id)
        & (CreditImplied.as_of == latest.c.as_of),
    )
    return {item.instrument_id: item for item in session.scalars(stmt)}


def latest_credit_anchors(session: Session) -> list[CreditAnchor]:
    """The most recent ladder (unordered; callers sort by bucket)."""
    as_of = session.scalar(select(func.max(CreditAnchor.as_of)))
    if as_of is None:
        return []
    rows = list(session.scalars(select(CreditAnchor).where(CreditAnchor.as_of == as_of)))
    return rows


def top_opportunity_instrument_ids(session: Session, limit: int) -> list[int]:
    """Instrument ids of the latest Opportunities run, best rank first."""
    as_of = session.scalar(select(func.max(OpportunityScore.as_of)))
    if as_of is None:
        return []
    stmt = (
        select(OpportunityScore.instrument_id)
        .where(OpportunityScore.as_of == as_of)
        .order_by(OpportunityScore.rank)
        .limit(limit)
    )
    return [int(item) for item in session.scalars(stmt)]


def _upsert_chunks(
    session: Session, model: Any, rows: Sequence[dict[str, object]], keys: Sequence[str]
) -> int:
    if not rows:
        return 0
    for start in range(0, len(rows), 1000):
        chunk = list(rows[start : start + 1000])
        stmt = insert(model).values(chunk)
        columns = [key for key in chunk[0] if key not in keys]
        stmt = stmt.on_conflict_do_update(
            index_elements=list(keys),
            set_={key: getattr(stmt.excluded, key) for key in columns},
        )
        session.execute(stmt)
    return len(rows)


def replace_option_chain(
    session: Session, instrument_id: int, as_of: date, rows: Sequence[dict[str, object]]
) -> int:
    """One chain per name per session: a re-run replaces the day's rows."""
    session.execute(
        delete(OptionChainSnapshot).where(
            (OptionChainSnapshot.instrument_id == instrument_id)
            & (OptionChainSnapshot.as_of == as_of)
        )
    )
    return _upsert_chunks(
        session,
        OptionChainSnapshot,
        [{"instrument_id": instrument_id, "as_of": as_of, **row} for row in rows],
        ("instrument_id", "as_of", "expiry", "kind", "strike"),
    )


def upsert_option_stats(session: Session, rows: Sequence[dict[str, object]]) -> int:
    return _upsert_chunks(session, OptionStats, rows, ("instrument_id", "as_of"))


def upsert_options_market_stats(session: Session, rows: Sequence[dict[str, object]]) -> int:
    return _upsert_chunks(session, OptionsMarketStats, rows, ("as_of", "product"))


def latest_option_stats(session: Session, instrument_id: int) -> OptionStats | None:
    return session.scalar(
        select(OptionStats)
        .where(OptionStats.instrument_id == instrument_id)
        .order_by(OptionStats.as_of.desc())
        .limit(1)
    )


def option_iv_history(
    session: Session, instrument_id: int, *, before: date, limit: int = 252
) -> list[Decimal]:
    """Stored 30d ATM IVs up to and including `before`, oldest first."""
    stmt = (
        select(OptionStats.atm_iv_30d)
        .where(
            (OptionStats.instrument_id == instrument_id)
            & (OptionStats.as_of <= before)
            & OptionStats.atm_iv_30d.is_not(None)
        )
        .order_by(OptionStats.as_of.desc())
        .limit(limit)
    )
    return list(reversed(list(session.scalars(stmt))))


def option_chain_rows(
    session: Session, instrument_id: int, as_of: date
) -> list[OptionChainSnapshot]:
    stmt = (
        select(OptionChainSnapshot)
        .where(
            (OptionChainSnapshot.instrument_id == instrument_id)
            & (OptionChainSnapshot.as_of == as_of)
        )
        .order_by(OptionChainSnapshot.expiry, OptionChainSnapshot.strike)
    )
    return list(session.scalars(stmt))


def options_market_dates(session: Session) -> set[date]:
    return set(session.scalars(select(OptionsMarketStats.as_of).distinct()))


def options_market_history(session: Session, *, start: date) -> list[OptionsMarketStats]:
    stmt = (
        select(OptionsMarketStats)
        .where(OptionsMarketStats.as_of >= start)
        .order_by(OptionsMarketStats.as_of, OptionsMarketStats.product)
    )
    return list(session.scalars(stmt))


def upsert_cot_positions(session: Session, rows: Sequence[dict[str, object]]) -> int:
    return _upsert_chunks(session, CotPosition, rows, ("contract_code", "report_date"))


def cot_history(
    session: Session, codes: Sequence[str], *, start: date
) -> dict[str, list[CotPosition]]:
    """Weekly TFF rows per contract code since `start`, oldest first."""
    stmt = (
        select(CotPosition)
        .where(CotPosition.contract_code.in_(list(codes)) & (CotPosition.report_date >= start))
        .order_by(CotPosition.contract_code, CotPosition.report_date)
    )
    out: dict[str, list[CotPosition]] = {code: [] for code in codes}
    for row in session.execute(stmt).scalars():
        out.setdefault(row.contract_code, []).append(row)
    return out


def latest_cot_date(session: Session) -> date | None:
    return session.scalar(select(func.max(CotPosition.report_date)))


def active_instruments(session: Session) -> list[Instrument]:
    stmt = select(Instrument).where(Instrument.is_active.is_(True)).order_by(Instrument.ticker)
    return list(session.scalars(stmt))


def upsert_short_interest(session: Session, rows: Sequence[dict[str, object]]) -> int:
    return _upsert_chunks(session, ShortInterest, rows, ("instrument_id", "settlement_date"))


def short_interest_dates(session: Session) -> set[date]:
    return set(session.scalars(select(ShortInterest.settlement_date).distinct()))


def latest_short_interest(session: Session, instrument_id: int) -> ShortInterest | None:
    return session.scalar(
        select(ShortInterest)
        .where(ShortInterest.instrument_id == instrument_id)
        .order_by(ShortInterest.settlement_date.desc())
        .limit(1)
    )


def latest_shares(session: Session, instrument_id: int) -> Decimal | None:
    """Shares outstanding from the latest TTM row that carries them (SEC)."""
    return session.scalar(
        select(MetricTtm.shares)
        .where((MetricTtm.instrument_id == instrument_id) & MetricTtm.shares.is_not(None))
        .order_by(MetricTtm.as_of.desc())
        .limit(1)
    )


def upsert_eps_revisions(session: Session, rows: Sequence[dict[str, object]]) -> int:
    return _upsert_chunks(session, EpsRevisionRow, rows, ("instrument_id", "as_of", "period"))


def latest_eps_revisions(session: Session, instrument_id: int) -> list[EpsRevisionRow]:
    """All periods of the latest stored day for a name."""
    latest = session.scalar(
        select(func.max(EpsRevisionRow.as_of)).where(EpsRevisionRow.instrument_id == instrument_id)
    )
    if latest is None:
        return []
    return list(
        session.scalars(
            select(EpsRevisionRow).where(
                (EpsRevisionRow.instrument_id == instrument_id) & (EpsRevisionRow.as_of == latest)
            )
        )
    )


@dataclass(frozen=True)
class FreshnessDates:
    """Latest stored date per data domain, for the freshness strip. No vendor I/O."""

    quotes_as_of: datetime | None
    spy_last_bar: date | None
    dgs10_last: date | None
    sec_finished_at: datetime | None
    sec_facts_as_of: date | None
    ttm_names: int
    ttm_older_than_cutoff: int
    scores_as_of: date | None
    rrg_as_of: date | None
    outlook_as_of: date | None


def freshness_dates(
    session: Session, *, ttm_cutoff: date, quote_tickers: Sequence[str]
) -> FreshnessDates:
    latest_ttm = (
        select(MetricTtm.instrument_id, func.max(MetricTtm.as_of).label("as_of"))
        .join(UniverseMember, UniverseMember.instrument_id == MetricTtm.instrument_id)
        .join(Universe, Universe.id == UniverseMember.universe_id)
        .where(Universe.name == "valuation")
        .group_by(MetricTtm.instrument_id)
        .subquery()
    )
    ttm_names, ttm_old = session.execute(
        select(
            func.count(),
            func.count().filter(latest_ttm.c.as_of < ttm_cutoff),
        ).select_from(latest_ttm)
    ).one()
    spy_last_bar = session.scalar(
        select(func.max(BarDaily.date))
        .join(Instrument, Instrument.id == BarDaily.instrument_id)
        .where(Instrument.ticker == "SPY")
    )
    # Same tickers as the Live header, so the strip and the page show one quote time.
    quotes_as_of = session.scalar(
        select(func.max(QuoteLatest.as_of))
        .join(Instrument, Instrument.id == QuoteLatest.instrument_id)
        .where(Instrument.ticker.in_(list(quote_tickers)))
    )
    sec_ok = (JobRun.job_name == "ingest_sec", JobRun.status == "ok")
    # The run date alone hides a stale bulk file; full ingest_sec runs record the data date.
    sec_facts = session.scalar(
        select(JobRun.extra["facts_as_of"].astext)
        .where(*sec_ok, JobRun.extra.has_key("facts_as_of"))
        .order_by(JobRun.finished_at.desc())
        .limit(1)
    )
    return FreshnessDates(
        quotes_as_of=quotes_as_of,
        spy_last_bar=spy_last_bar,
        dgs10_last=session.scalar(
            select(func.max(MacroObservation.date)).where(MacroObservation.series_id == "DGS10")
        ),
        sec_finished_at=session.scalar(select(func.max(JobRun.finished_at)).where(*sec_ok)),
        sec_facts_as_of=date.fromisoformat(sec_facts) if sec_facts else None,
        ttm_names=int(ttm_names or 0),
        ttm_older_than_cutoff=int(ttm_old or 0),
        scores_as_of=session.scalar(select(func.max(OpportunityScore.as_of))),
        rrg_as_of=session.scalar(select(func.max(RrgPoint.as_of))),
        outlook_as_of=session.scalar(select(func.max(OutlookReport.as_of))),
    )
