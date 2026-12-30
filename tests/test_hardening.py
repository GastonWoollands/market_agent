from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import delete, func, select, text

from ingest.retry import http_get, retry_call, retryable_status
from ingest.yahoo.errors import YahooHttpError
from ingest.yahoo.rate_limit import TokenBucket
from jobs.runtime import MIGRATE_HINT, schema_behind_error
from store.canonical import DailyBar, IntradayBar
from store.catalog import CatalogInstrument
from store.engine import session_scope
from store.models import BarDaily, BarIntraday, Instrument, ValuationDaily
from store.repos import (
    delete_valuation_daily,
    upsert_daily_bars,
    upsert_instrument,
    upsert_intraday_bars,
    upsert_valuation_daily,
)


def test_alembic_has_one_head() -> None:
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    heads = script.get_heads()
    assert heads == ["0029_instrument_currency"], heads


def test_schema_behind_error_maps_missing_table() -> None:
    class UndefinedTable(Exception):
        pass

    wrapped = Exception("wrapper")
    wrapped.orig = UndefinedTable('relation "policy_item" does not exist')
    err = schema_behind_error(wrapped)
    assert err is not None
    assert str(err) == MIGRATE_HINT
    assert schema_behind_error(RuntimeError("yahoo 429")) is None


def test_retryable_status_never_retries_429() -> None:
    assert retryable_status(429) is False
    assert retryable_status(None) is True
    assert retryable_status(503) is True
    assert retryable_status(400) is False


def test_retry_call_retries_timeout_then_succeeds() -> None:
    calls = {"n": 0}

    def once() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise YahooHttpError("timeout")
        return "ok"

    result = retry_call(
        once,
        retryable=lambda exc: isinstance(exc, YahooHttpError),
        sleep=lambda _: None,
    )
    assert result == "ok"
    assert calls["n"] == 3


def test_retry_call_does_not_retry_429() -> None:
    calls = {"n": 0}

    def once() -> str:
        calls["n"] += 1
        raise YahooHttpError("rate limited", status_code=429)

    with pytest.raises(YahooHttpError):
        retry_call(
            once,
            retryable=lambda exc: (
                isinstance(exc, YahooHttpError) and retryable_status(exc.status_code)
            ),
            sleep=lambda _: None,
        )
    assert calls["n"] == 1


def test_http_get_retries_503_then_returns() -> None:
    class FakeHttp:
        def __init__(self) -> None:
            self.n = 0

        def get(self, url: str, params: object = None) -> httpx.Response:
            self.n += 1
            request = httpx.Request("GET", url)
            status = 503 if self.n < 2 else 200
            return httpx.Response(status, request=request, text="ok")

    http = FakeHttp()
    bucket = TokenBucket(rate=100.0, burst=5)
    response = http_get(http, bucket, "https://example.test/x", sleep=lambda _: None)  # type: ignore[arg-type]
    assert response.status_code == 200
    assert http.n == 2


def test_http_get_returns_429_without_retry() -> None:
    class FakeHttp:
        def __init__(self) -> None:
            self.n = 0

        def get(self, url: str, params: object = None) -> httpx.Response:
            self.n += 1
            request = httpx.Request("GET", url)
            return httpx.Response(429, request=request, text="no")

    http = FakeHttp()
    bucket = TokenBucket(rate=100.0, burst=5)
    response = http_get(http, bucket, "https://example.test/x", sleep=lambda _: None)  # type: ignore[arg-type]
    assert response.status_code == 429
    assert http.n == 1


def _postgres_up() -> bool:
    try:
        with session_scope() as session:
            session.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _postgres_up(), reason="postgres not available")
def test_yahoo_rerun_does_not_duplicate_daily_or_intraday_bars() -> None:
    ticker = "ZZHDN"
    item = CatalogInstrument(ticker=ticker, yahoo=ticker, name="Hardening fixture")
    day = date(2024, 1, 2)
    daily = DailyBar(
        yahoo_symbol=ticker,
        date=day,
        open=Decimal("1"),
        high=Decimal("1"),
        low=Decimal("1"),
        close=Decimal("1"),
        adj_close=Decimal("1"),
        volume=1,
    )
    ts = datetime(2024, 1, 2, 14, 30, tzinfo=UTC)
    intra = IntradayBar(
        yahoo_symbol=ticker,
        ts=ts,
        interval="5m",
        open=Decimal("1"),
        high=Decimal("1"),
        low=Decimal("1"),
        close=Decimal("1"),
        volume=1,
    )
    with session_scope() as session:
        instrument = upsert_instrument(session, item)
        session.flush()
        iid = instrument.id
        upsert_daily_bars(session, iid, [daily])
        upsert_daily_bars(session, iid, [daily])
        upsert_intraday_bars(session, iid, [intra])
        upsert_intraday_bars(session, iid, [intra])
        daily_n = session.execute(
            select(func.count()).select_from(BarDaily).where(BarDaily.instrument_id == iid)
        ).scalar_one()
        intra_n = session.execute(
            select(func.count()).select_from(BarIntraday).where(BarIntraday.instrument_id == iid)
        ).scalar_one()
        session.execute(delete(BarIntraday).where(BarIntraday.instrument_id == iid))
        session.execute(delete(BarDaily).where(BarDaily.instrument_id == iid))
        session.execute(delete(Instrument).where(Instrument.id == iid))
    assert daily_n == 1
    assert intra_n == 1


@pytest.mark.skipif(not _postgres_up(), reason="postgres not available")
def test_catalog_upsert_keeps_stored_cik() -> None:
    ticker = "ZZCIK"
    with session_scope() as session:
        sec = CatalogInstrument(ticker=ticker, yahoo=ticker, name="SEC row", cik="0000000001")
        iid = upsert_instrument(session, sec).id
        catalog = CatalogInstrument(ticker=ticker, yahoo=ticker, name="Catalog row")
        kept = upsert_instrument(session, catalog).cik
        session.execute(delete(Instrument).where(Instrument.id == iid))
    assert kept == "0000000001"


@pytest.mark.skipif(not _postgres_up(), reason="postgres not available")
def test_unvalued_member_loses_its_stored_multiples() -> None:
    with session_scope() as session:
        kept, gone = (
            upsert_instrument(session, CatalogInstrument(ticker=t, yahoo=t, name=t))
            for t in ("ZZVKP", "ZZVGN")
        )
        session.flush()
        ids = [kept.id, gone.id]
        rows = [
            {
                "instrument_id": iid,
                "as_of": day,
                "ev": Decimal("100"),
                "ebitda": Decimal("10"),
                "ev_ebitda": Decimal("10"),
                "comparable": False,
                "sample_size": 1,
            }
            for iid in ids
            for day in (date(2026, 11, 19), date(2026, 11, 20))
        ]
        upsert_valuation_daily(session, rows)
        cleared = delete_valuation_daily(session, [gone.id])
        assert delete_valuation_daily(session, []) == 0
        left = dict(
            session.execute(
                select(ValuationDaily.instrument_id, func.count())
                .where(ValuationDaily.instrument_id.in_(ids))
                .group_by(ValuationDaily.instrument_id)
            ).all()
        )
        session.execute(delete(ValuationDaily).where(ValuationDaily.instrument_id.in_(ids)))
        session.execute(delete(Instrument).where(Instrument.id.in_(ids)))
    assert cleared == 2
    assert left == {kept.id: 2}
