from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete

from analytics.price_freshness import STALE_SESSIONS, PriceFreshness
from jobs.prune_valuation import PriceRun, price_run_issue
from store.canonical import DailyBar
from store.catalog import CatalogInstrument
from store.engine import session_scope
from store.models import BarDaily, Instrument
from store.repos import (
    drop_membership,
    ensure_membership,
    instruments_in_universe,
    last_bar_dates,
    recent_session_dates,
    upsert_daily_bars,
    upsert_instrument,
    upsert_universe,
)
from tests.test_hardening import _postgres_up

# Mon 2026-11-23 .. Tue 2026-12-01, Thanksgiving (11-26) closed.
SESSIONS = [
    date(2026, 11, 23),
    date(2026, 11, 24),
    date(2026, 11, 25),
    date(2026, 11, 27),
    date(2026, 11, 30),
    date(2026, 12, 1),
]


def test_cutoff_is_the_fifth_latest_session() -> None:
    freshness = PriceFreshness.from_sessions(SESSIONS)
    assert freshness is not None
    assert freshness.cutoff == SESSIONS[-STALE_SESSIONS] == date(2026, 11, 24)


def test_a_holiday_week_does_not_make_live_names_stale() -> None:
    freshness = PriceFreshness.from_sessions(SESSIONS)
    assert freshness is not None
    assert not freshness.is_stale(date(2026, 11, 25))
    assert not freshness.is_stale(date(2026, 12, 1))
    assert freshness.is_stale(date(2026, 11, 23))


def test_a_name_without_bars_is_new_not_stale() -> None:
    freshness = PriceFreshness.from_sessions(SESSIONS)
    assert freshness is not None
    assert not freshness.is_stale(None)
    assert freshness.stale_ids({1: None, 2: date(2026, 10, 30), 3: date(2026, 12, 1)}) == [2]


def test_short_calendar_calls_nothing_stale() -> None:
    assert PriceFreshness.from_sessions(SESSIONS[: STALE_SESSIONS - 1]) is None
    assert PriceFreshness.from_sessions([]) is None


def test_duplicate_session_dates_do_not_move_the_cutoff() -> None:
    freshness = PriceFreshness.from_sessions([*SESSIONS, *SESSIONS])
    assert freshness is not None
    assert freshness.cutoff == date(2026, 11, 24)


def _bar(symbol: str, day: date) -> DailyBar:
    price = Decimal("10")
    return DailyBar(
        yahoo_symbol=symbol,
        date=day,
        open=price,
        high=price,
        low=price,
        close=price,
        adj_close=price,
    )


@pytest.mark.skipif(not _postgres_up(), reason="postgres not available")
def test_repos_read_last_bar_and_calendar_and_drop_membership() -> None:
    start = date(2026, 1, 5)
    with session_scope() as session:
        live, gone, new = (
            upsert_instrument(session, CatalogInstrument(ticker=t, yahoo=t, name=t))
            for t in ("ZZPLIVE", "ZZPGONE", "ZZPNEW")
        )
        session.flush()
        ids = [live.id, gone.id, new.id]
        days = [start + timedelta(days=i) for i in range(8)]
        upsert_daily_bars(session, live.id, [_bar("ZZPLIVE", day) for day in days])
        upsert_daily_bars(session, gone.id, [_bar("ZZPGONE", day) for day in days[:3]])
        last = last_bar_dates(session, ids)
        calendar = recent_session_dates(session, "ZZPLIVE", limit=5)
        universe = upsert_universe(session, "zz_prune_test", None)
        session.flush()
        for instrument_id in ids:
            ensure_membership(session, universe.id, instrument_id)
        dropped = drop_membership(session, universe.id, gone.id)
        left = [item.ticker for item in instruments_in_universe(session, "zz_prune_test")]
        session.execute(delete(BarDaily).where(BarDaily.instrument_id.in_(ids)))
        session.execute(delete(Instrument).where(Instrument.id.in_(ids)))
        session.delete(universe)
    assert last == {live.id: days[-1], gone.id: days[2]}
    assert new.id not in last
    assert calendar == days[-5:]
    assert dropped is True
    assert left == ["ZZPLIVE", "ZZPNEW"]
    assert PriceFreshness.from_sessions(days) is not None


def _run(**overrides: object) -> PriceRun:
    fields: dict[str, object] = {
        "status": "ok",
        "finished_at": datetime(2026, 12, 1, 17, 26, tzinfo=UTC),
        "failures": 0,
        "resume": False,
    }
    fields.update(overrides)
    return PriceRun(**fields)  # type: ignore[arg-type]


NOW = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)


def test_a_full_clean_recent_price_run_vouches_for_the_bars() -> None:
    assert price_run_issue(_run(), NOW) is None


@pytest.mark.parametrize(
    ("run", "needle"),
    [
        (None, "no valuation price run"),
        (_run(status="error"), "is error"),
        (_run(status="running", finished_at=None), "is running"),
        (_run(resume=True), "--resume"),
        (_run(failures=3), "3 failures"),
        (_run(finished_at=datetime(2026, 11, 29, 17, 26, tzinfo=UTC)), "over 36 h"),
    ],
)
def test_an_unvouched_price_run_blocks_the_prune(run: PriceRun | None, needle: str) -> None:
    issue = price_run_issue(run, NOW)
    assert issue is not None and needle in issue
