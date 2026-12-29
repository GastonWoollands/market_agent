from datetime import date

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from jobs import ingest_calendar
from store.canonical import CalendarEvent
from store.catalog import CatalystsFile, load_catalysts
from store.engine import engine
from store.models import EventItem
from store.repos import delete_dropped_events, upsert_events


def _postgres_up() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _event(slug: str, day: date, source: str) -> CalendarEvent:
    return CalendarEvent(slug=slug, date=day, title="Fixture", kind="other", source=source)


@pytest.mark.skipif(not _postgres_up(), reason="postgres not available")
def test_a_moved_date_disappears_but_history_and_other_sources_stay() -> None:
    today = date(2090, 6, 15)
    events = [
        _event("zz:past", date(2090, 6, 14), "zz_yaml"),
        _event("zz:moved", date(2090, 12, 8), "zz_yaml"),
        _event("zz:kept", date(2090, 11, 17), "zz_yaml"),
        _event("zz:other", date(2090, 12, 8), "zz_vendor"),
    ]
    with Session(engine) as session:
        upsert_events(session, events)
        removed = delete_dropped_events(session, source="zz_yaml", keep=["zz:kept"], since=today)
        left = set(session.scalars(select(EventItem.slug).where(EventItem.slug.like("zz:%"))))
        session.rollback()

    assert removed == ["zz:moved"]
    assert left == {"zz:past", "zz:kept", "zz:other"}


def test_a_mistyped_section_is_rejected() -> None:
    with pytest.raises(ValueError, match="jolt"):
        CatalystsFile.model_validate({"jolt": [{"date": "2027-01-05", "title": "JOLTS"}]})


def test_a_missing_series_stops_the_job_before_it_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = load_catalysts().model_copy(update={"jolts": []})
    monkeypatch.setattr(ingest_calendar, "load_catalysts", lambda: catalog)
    monkeypatch.setattr(ingest_calendar, "session_scope", lambda: pytest.fail("must not write"))
    with pytest.raises(RuntimeError, match="no dates for: jolts"):
        ingest_calendar.ingest(skip_finnhub=True)
