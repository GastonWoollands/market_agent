from datetime import UTC, date, datetime

from ingest.finnhub.parse import events_from_earnings
from ingest.news_rss.parse import headlines_from_rss
from jobs.ingest_calendar import events_from_yaml, short_horizons
from store.catalog import load_catalysts, load_news_queries

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Google News</title>
    <item>
      <title>Treasury yields hold near 4.7% - Reuters</title>
      <link>https://news.google.com/rss/articles/abc</link>
      <guid isPermaLink="false">guid-abc</guid>
      <pubDate>Tue, 18 Aug 2026 12:00:00 GMT</pubDate>
      <source url="https://www.reuters.com">Reuters</source>
    </item>
  </channel>
</rss>
"""


def test_news_queries_yaml_has_rates_and_inflation() -> None:
    catalog = load_news_queries()
    categories = {item.category for item in catalog.buckets}
    assert {"rates", "inflation", "sector", "growth", "ecb", "geo", "fiscal"} <= categories
    assert all(item.queries for item in catalog.buckets)


def test_rss_parse_uses_guid_and_publisher() -> None:
    items = headlines_from_rss(RSS, category="rates", query="Treasury yields 10-year")
    assert len(items) == 1
    assert items[0].guid == "guid-abc"
    assert items[0].publisher == "Reuters"
    assert items[0].category == "rates"
    assert items[0].published_at == datetime(2026, 8, 18, 12, 0, tzinfo=UTC)


def test_catalysts_yaml_has_remaining_2026_fomc_and_cpi() -> None:
    catalog = load_catalysts()
    events = events_from_yaml(catalog)
    kinds = {item.kind for item in events}
    assert {
        "fomc",
        "cpi",
        "pce",
        "nfp",
        "gdp",
        "jolts",
        "election",
        "central_bank",
        "speech",
        "minutes",
        "beige_book",
        "ism",
        "treasury",
    } <= kinds
    assert all(item.source == "yaml" for item in events)
    fomc_dates = {item.date for item in events if item.kind == "fomc"}
    assert date(2026, 9, 16) in fomc_dates
    assert date(2026, 12, 9) in fomc_dates
    cpi_dates = {item.date for item in events if item.kind == "cpi"}
    assert date(2026, 9, 11) in cpi_dates
    nfp_dates = {item.date for item in events if item.kind == "nfp"}
    assert date(2026, 9, 4) in nfp_dates
    cb_titles = {item.title for item in events if item.kind == "central_bank"}
    assert "ECB decision" in cb_titles
    assert "BoE decision" in cb_titles
    slugs = [item.slug for item in events]
    assert len(slugs) == len(set(slugs))
    speech_dates = {item.date for item in events if item.kind == "speech"}
    assert date(2026, 8, 28) in speech_dates
    minutes_dates = {item.date for item in events if item.kind == "minutes"}
    assert date(2026, 10, 7) in minutes_dates
    jackson = next(item for item in events if item.kind == "speech")
    assert "jackson-hole" in jackson.slug


def test_finnhub_earnings_filter_to_watchlist() -> None:
    payload = {
        "earningsCalendar": [
            {
                "date": "2026-08-20",
                "symbol": "AAPL",
                "hour": "amc",
                "epsEstimate": 1.5,
                "revenueEstimate": 90_000_000_000,
                "quarter": 3,
                "year": 2026,
            },
            {"date": "2026-08-20", "symbol": "ZZZZ", "hour": "bmo", "epsEstimate": 0.1},
        ]
    }
    events = events_from_earnings(payload, allowed={"AAPL", "NVDA"})
    assert len(events) == 1
    assert events[0].ticker == "AAPL"
    assert events[0].kind == "earnings"
    assert events[0].source == "finnhub"
    assert events[0].slug == "finnhub:AAPL:2026-08-20"
    assert "after close" in events[0].title


def test_empty_earnings_calendar_is_ok() -> None:
    assert events_from_earnings({"earningsCalendar": []}, allowed={"AAPL"}) == []


def test_finnhub_asks_each_watchlist_symbol() -> None:
    import httpx

    from ingest.finnhub.client import FinnhubClient

    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        symbol = request.url.params.get("symbol")
        seen.append(symbol)
        rows = [{"symbol": symbol, "date": "2026-11-02", "hour": "amc"}] if symbol else []
        return httpx.Response(200, json={"earningsCalendar": rows})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    with FinnhubClient("test-key", rate=100.0, client=http) as client:
        events = client.fetch_earnings(
            start=date(2026, 10, 29), end=date(2026, 11, 12), symbols={"nvda", "AAPL"}
        )
    assert seen == ["AAPL", "NVDA"]
    assert sorted(event.slug for event in events) == [
        "finnhub:AAPL:2026-11-02",
        "finnhub:NVDA:2026-11-02",
    ]


def test_yaml_events_carry_release_time() -> None:
    from store.catalog import CatalystItem, CatalystsFile

    catalog = CatalystsFile(
        default_times={"fomc": "14:00", "cpi": "08:30"},
        fomc=[CatalystItem(date=date(2026, 12, 9), title="FOMC decision + SEP", sep=True)],
        cpi=[
            CatalystItem(date=date(2026, 11, 10), title="CPI (October)"),
            CatalystItem(date=date(2026, 12, 10), title="CPI (November)", time="08:45"),
        ],
        other=[CatalystItem(date=date(2026, 10, 30), title="BoJ decision", type="central_bank")],
    )
    by_title = {event.title: event for event in events_from_yaml(catalog)}
    assert by_title["FOMC decision + SEP"].extra == {"sep": True, "time_et": "14:00"}
    assert by_title["CPI (October)"].extra == {"time_et": "08:30"}
    assert by_title["CPI (November)"].extra == {"time_et": "08:45"}
    assert by_title["BoJ decision"].extra is None
    real = events_from_yaml(load_catalysts())
    assert all((event.extra or {}).get("time_et") for event in real if event.kind == "cpi")


def test_catalysts_yaml_lists_published_2027_calendars() -> None:
    events = events_from_yaml(load_catalysts())
    by_kind: dict[str, set[date]] = {}
    for item in events:
        by_kind.setdefault(item.title if item.kind == "central_bank" else item.kind, set()).add(
            item.date
        )
    # Revised by the Fed on 2026-11-12: no October decision, December moved to November.
    fomc = {day for day in by_kind["fomc"] if day.year == 2027}
    assert len(fomc) == 7 and max(fomc) == date(2027, 11, 17)
    assert date(2027, 10, 27) not in fomc
    assert len([day for day in by_kind["jolts"] if day.year == 2027]) == 12
    assert len([day for day in by_kind["ism"] if day.year == 2027]) == 24
    assert date(2027, 1, 13) in by_kind["beige_book"]
    assert date(2027, 2, 3) in by_kind["treasury"]
    assert date(2027, 1, 13) in by_kind["cpi"] and date(2027, 12, 10) in by_kind["cpi"]
    assert date(2027, 1, 8) in by_kind["nfp"] and date(2027, 12, 3) in by_kind["nfp"]
    assert date(2027, 1, 28) in by_kind["gdp"] and date(2027, 12, 22) in by_kind["pce"]
    assert date(2027, 2, 4) in by_kind["ECB decision"]
    assert date(2027, 2, 4) in by_kind["BoE decision"]
    assert date(2027, 1, 22) in by_kind["BoJ decision"]
    # Release days only: none of the official dates falls on a weekend.
    assert not [item for item in events if item.date.weekday() >= 5]


def test_catalysts_yaml_sections_are_sorted_without_repeats() -> None:
    catalog = load_catalysts()
    for name in ("fomc", "cpi", "pce", "nfp", "gdp", "jolts", "minutes", "beige_book", "ism"):
        days = [item.date for item in getattr(catalog, name)]
        assert days == sorted(days) and len(days) == len(set(days)), name
    for title in ("ECB decision", "BoE decision", "BoJ decision"):
        days = [item.date for item in catalog.other if item.title == title]
        assert days == sorted(days) and len(days) == len(set(days)), title


def test_short_horizons_flags_series_that_end_soon() -> None:
    from store.canonical import CalendarEvent

    def event(kind: str, day: date, title: str = "x") -> CalendarEvent:
        return CalendarEvent(
            slug=f"{kind}-{title}-{day}", date=day, title=title, kind=kind, source="yaml"
        )

    events = [
        event("cpi", date(2027, 12, 10)),
        event("jolts", date(2026, 12, 1)),
        event("central_bank", date(2027, 12, 16), "ECB decision"),
        event("central_bank", date(2026, 11, 20), "PBOC decision"),
        event("election", date(2026, 11, 3)),
    ]
    assert short_horizons(events, date(2026, 10, 30)) == [
        "PBOC decision (last 2026-11-20)",
        "jolts (last 2026-12-01)",
    ]
