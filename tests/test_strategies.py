"""Strategy engine, Turnaround and its validation. No network."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from analytics.strategies.base import Check, Eligibility
from analytics.strategies.config import StrategiesFile, load_strategies
from analytics.strategies.history import Bars, NameHistory
from analytics.strategies.turnaround import Turnaround
from analytics.strategies.validation import StrategyStudy, month_ends
from jobs.strategy_data import StalePrices, shared_session
from jobs.validate_strategy import refusal
from store.catalog import CatalogInstrument
from store.engine import engine
from store.models import JobRun
from store.repos import (
    bar_series,
    ensure_membership,
    last_full_price_run,
    replace_strategy_signals,
    save_strategy_validation,
    strategy_rules_hashes,
    strategy_validation,
    upsert_instrument,
    upsert_universe,
)

CONFIG = load_strategies()
RULE = Turnaround(CONFIG.turnaround)
GATE = Eligibility(CONFIG.eligible)
ENDS = [
    date(2023, 9, 30), date(2023, 12, 31), date(2024, 3, 31), date(2024, 6, 30),
    date(2024, 9, 30), date(2024, 12, 31), date(2025, 3, 31), date(2025, 6, 30),
    date(2025, 9, 30),
]  # fmt: skip
# Falls against the year before for three quarters, then grows 10% against 80.
TURN = [100, 100, 100, 100, 80, 90, 85, 95, 88]
DAY = date(2025, 11, 30)


def _quarters(revenue: list[int] = TURN, *, ebit: int = 5, cfo: int = 4) -> list[Any]:
    return [
        _quarter(end, value, ebit=ebit, cfo=cfo) for end, value in zip(ENDS, revenue, strict=True)
    ]


def _quarter(
    end: date, revenue: int, *, filed: date | None = None, ebit: int | None = 5, cfo: int = 4
) -> Any:
    return SimpleNamespace(
        period_end=end,
        filed_at=filed or end + timedelta(days=40),
        revenue=Decimal(revenue),
        ebit=None if ebit is None else Decimal(ebit),
        cfo=Decimal(cfo),
    )


def _history(
    closes: list[float],
    *,
    first: date = date(2024, 6, 3),
    quarters: list[Any] | None = None,
    sector: str | None = "Industrials",
    number: int = 1,
    ttm: float | None = None,
    shares: float = 1e7,
) -> NameHistory:
    quarters = _quarters() if quarters is None else quarters
    days = [day.astype(object) for day in np.busday_offset(first, range(len(closes)), "forward")]
    price = np.array(closes, dtype=float)
    total = float(sum(row.revenue for row in quarters[-4:])) if ttm is None else ttm
    return NameHistory(
        instrument_id=number,
        ticker=f"N{number}",
        sector=sector,
        bars=Bars(days, price, price, price * 1e6),
        versions=quarters,
        ttm={quarters[-1].period_end: (total, shares)} if quarters else {},
    )


def _fallen(length: int = 400) -> list[float]:
    return [100.0] * 250 + [40.0] * (length - 250)


def _states(history: NameHistory, day: date = DAY) -> dict[str, str]:
    snap = history.on(day)
    assert snap is not None
    return {check.rule: check.state for check in RULE.checks(snap)}


# --- the point-in-time view ----------------------------------------------------------------


def test_a_value_filed_after_the_day_is_never_used() -> None:
    before = _history(_fallen()).on(DAY)
    late = _quarters()
    late.append(_quarter(ENDS[-1], 500, filed=DAY + timedelta(days=1)))
    late.append(_quarter(date(2025, 12, 31), 900, filed=DAY + timedelta(days=60)))
    after = _history(_fallen(), quarters=late).on(DAY)
    assert before is not None and after is not None
    assert [int(q.revenue) for q in after.quarters] == [int(q.revenue) for q in before.quarters]
    assert RULE.matches(before) == RULE.matches(after)
    # From the next day on the restated value is the known one.
    known = _history(_fallen(), quarters=late).on(DAY + timedelta(days=1))
    assert known is not None and int(known.quarters[-1].revenue) == 500


def test_a_price_after_the_day_is_never_used() -> None:
    closes = _fallen()
    history = _history(closes)
    last = history.bars.days.index(history.on(DAY).last_bar)  # type: ignore[union-attr]
    future = _history(closes[: last + 1] + [9999.0] * 20)
    assert future.on(DAY) == history.on(DAY)


def test_the_high_is_one_year_long() -> None:
    snap = _history([500.0] * 20 + [100.0] * 300).on(date(2025, 12, 31))
    assert snap is not None and snap.high == 100.0


def test_a_ttm_row_dated_a_few_days_apart_is_the_same_quarter() -> None:
    history = _history(_fallen())
    history._ttm = {ENDS[-1] - timedelta(days=2): (400.0, 1e7)}
    assert history.on(DAY).shares == 1e7  # type: ignore[union-attr]
    history._ttm = {ENDS[-2]: (400.0, 1e7)}
    assert history.on(DAY).shares is None  # type: ignore[union-attr]


# --- which session is read -----------------------------------------------------------------

DAYS = [date(2026, 12, day) for day in (21, 22, 23, 24, 28, 29)]
EVENING = datetime(2026, 12, 29, 22, 0, tzinfo=UTC)


def test_the_session_is_one_that_most_names_have() -> None:
    # One watchlist name already has the 29th.
    bars = {"valuation": [DAYS[:-1]] * 9 + [DAYS], "small_cap": [DAYS] * 3}
    assert shared_session(bars, dict.fromkeys(bars, EVENING)) == DAYS[-2]


def test_prices_downloaded_before_the_close_do_not_count() -> None:
    bars = {"valuation": [DAYS] * 3}
    noon = datetime(2026, 12, 29, 17, 0, tzinfo=UTC)
    assert shared_session(bars, {"valuation": noon}) == DAYS[-2]
    assert shared_session(bars, {"valuation": EVENING}) == DAYS[-1]


def test_a_universe_with_old_prices_stops_the_run() -> None:
    old = [day - timedelta(days=21) for day in DAYS]
    bars = {"valuation": [DAYS] * 3, "small_cap": [old] * 3}
    with pytest.raises(StalePrices, match="small-caps"):
        shared_session(bars, dict.fromkeys(bars, EVENING))
    with pytest.raises(StalePrices):
        shared_session(bars, {"valuation": EVENING})


# --- Turnaround ----------------------------------------------------------------------------


def test_turnaround_matches_a_fallen_name_whose_sales_turn() -> None:
    assert set(_states(_history(_fallen())).values()) == {"pass"}


@pytest.mark.parametrize(
    ("rule", "history"),
    [
        ("fall_from_high", _history([100.0] * 400)),
        ("revenue_growing", _history(_fallen(), quarters=_quarters([*TURN[:-1], 79]))),
        ("revenue_growing", _history(_fallen(), quarters=_quarters([*TURN[:-1], 200], ebit=0))),
        ("was_falling", _history(_fallen(), quarters=_quarters([90] * 4 + [100] * 5))),
        ("cash_flow", _history(_fallen(), quarters=_quarters(cfo=-10))),
        (
            "margin_change",
            _history(_fallen(), quarters=[*_quarters()[:-1], _quarter(ENDS[-1], 88, ebit=0)]),
        ),
    ],
)
def test_each_rule_can_stop_a_name(rule: str, history: NameHistory) -> None:
    states = _states(history)
    assert states.pop(rule) == "fail"
    assert set(states.values()) == {"pass"}


def test_a_missing_input_is_unknown_and_never_matches() -> None:
    history = _history(_fallen(), quarters=_quarters()[-5:])  # Yubico: five quarters
    assert _states(history)["was_falling"] == "unknown"
    assert not RULE.matches(history.on(DAY))  # type: ignore[arg-type]
    assert Check.of("x", None, low=0).state == "unknown"


# --- who may be read -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("gap", "history"),
    [
        (None, _history(_fallen())),
        ("short_history", _history([40.0] * 100)),
        ("not_trading", _history(_fallen(300))),
        ("sector", _history(_fallen(), sector="Financials")),
        ("no_sector", _history(_fallen(), sector=None)),
        ("traded_value", _history([0.5] * 400)),
        ("no_quarters", _history(_fallen(), quarters=[])),
        ("old_quarter", _history(_fallen(), quarters=_quarters()[:-2])),
        ("no_shares", _history(_fallen(), shares=0)),
        ("ttm_mismatch", _history(_fallen(), ttm=500.0)),
    ],
)
def test_eligibility_names_the_rule(gap: str | None, history: NameHistory) -> None:
    assert GATE.gap(history.on(DAY)) == gap


# --- validation ----------------------------------------------------------------------------


def _rules(**changes: Any) -> Any:
    base = {"first_signal": date(2025, 11, 1), "horizons": {"1m": 20}, "draws": 200}
    passes = CONFIG.validation.passes.model_copy(update={"horizon": "1m", "min_signals": 1})
    update = {"holdout_from": date(2026, 6, 1), **base, **changes, "passes": passes}
    return CONFIG.validation.model_copy(update=update)


def _market(after: float = 80.0) -> list[NameHistory]:
    """One turnaround at 40 that ends at `after`, and six flat fallen names whose sales fall."""
    down = [*TURN[:-1], 70]
    split = _history(_fallen()).on(DAY)
    assert split is not None
    count = split.sessions + 1  # the entry session is still at 40
    winner = _history([*_fallen(count), *[after] * 60], number=1)
    others = [
        _history(_fallen(count + 60), quarters=_quarters(down), number=number)
        for number in range(2, 8)
    ]
    return [winner, *others]


def _study(names: list[NameHistory], **changes: Any) -> StrategyStudy:
    last = max(name.bars.days[-1] for name in names)
    return StrategyStudy(RULE, GATE, _rules(**changes), names, last_day=last)


def test_the_report_measures_from_the_next_close_and_after_costs() -> None:
    study = _study(_market())
    signals = study.signals()
    assert [(item.name.ticker, item.day) for item in signals.items] == [("N1", DAY)]
    report = study.report(signals, "development")
    result = report["horizons"]["1m"]
    assert result["strategy"]["mean"] == pytest.approx(1.0 - CONFIG.validation.round_trip_cost)
    assert result["similar"]["mean"] == pytest.approx(-CONFIG.validation.round_trip_cost)
    assert result["lookalikes"]["mean"] == pytest.approx(-CONFIG.validation.round_trip_cost)
    assert result["p_value"] < 0.05
    assert report["verdict"]["result"] == "pass"


def test_a_name_that_halves_fails_the_verdict() -> None:
    study = _study(_market(after=15.0))
    report = study.report(study.signals(), "development")
    assert report["horizons"]["1m"]["strategy"]["fell_half"] == 1.0
    assert report["verdict"]["result"] == "fail"


def test_no_result_that_ends_in_the_holdout_reaches_development() -> None:
    study = _study(_market(), holdout_from=date(2025, 12, 15))
    signals = study.signals()
    assert study.report(signals, "development")["horizons"]["1m"]["signals"] == 0
    assert study.report(signals, "development")["verdict"]["result"] == "too_few"
    assert study.report(signals, "holdout")["horizons"]["1m"]["signals"] == 1


def test_a_missing_newest_bar_is_not_a_delisting() -> None:
    names = _market()
    bars = names[0].bars
    entry = bars.days.index(names[0].on(DAY).last_bar) + 1  # type: ignore[union-attr]
    cut = entry + 19
    names[0].bars = Bars(bars.days[:cut], bars.close[:cut], bars.adj[:cut], bars.traded[:cut])
    study = StrategyStudy(RULE, GATE, _rules(), names, last_day=bars.days[entry + 22])
    assert study.report(study.signals(), "development")["horizons"]["1m"]["signals"] == 0


def test_lookalikes_are_compared_on_the_same_signals() -> None:
    study = _study(_market())
    signals = study.signals()
    signals.items.append(replace(signals.items[0], lookalikes=[]))
    result = study.report(signals, "development")["horizons"]["1m"]
    assert (result["signals"], result["lookalike_signals"]) == (2, 1)


def test_the_hash_follows_the_rules_and_not_the_validation() -> None:
    rules = CONFIG.turnaround.model_copy(update={"max_vs_high": -0.4})
    changed = CONFIG.model_copy(update={"turnaround": rules})
    assert changed.rules_hash("turnaround") != CONFIG.rules_hash("turnaround")
    other = CONFIG.model_copy(update={"validation": _rules()})
    assert other.rules_hash("turnaround") == CONFIG.rules_hash("turnaround")


def test_a_name_that_stays_on_the_list_counts_once() -> None:
    names = _market(after=41.0)
    assert len(_study(names).signals().items) == 1
    assert len(_study(names, repeat_after_days=1).signals().items) > 1


def test_a_name_that_stops_trading_is_closed_at_its_last_price() -> None:
    names = _market()
    bars = names[0].bars
    cut = bars.days.index(names[0].on(DAY).last_bar) + 5  # type: ignore[union-attr]
    names[0].bars = Bars(bars.days[:cut], bars.close[:cut], bars.adj[:cut], bars.traded[:cut])
    study = _study(names)
    assert study.report(study.signals(), "development")["horizons"]["1m"]["signals"] == 1


def test_month_ends() -> None:
    found = month_ends(date(2025, 12, 1), date(2026, 2, 28))
    assert found == [date(2025, 12, 31), date(2026, 1, 31), date(2026, 2, 28)]


def test_the_holdout_is_read_once_and_only_after_a_pass() -> None:
    rules = CONFIG.rules_of("turnaround")

    def stored(result: str, used: dict[str, Any] = rules) -> Any:
        report = {"verdict": {"result": result}}
        return SimpleNamespace(rules=used, report=report, read_at=datetime(2026, 12, 30))

    passed, failed = stored("pass"), stored("fail")
    assert refusal("development", rules, None, None) is None
    assert "not passed" in str(refusal("holdout", rules, None, None))
    assert "not passed" in str(refusal("holdout", rules, failed, None))
    assert refusal("holdout", rules, passed, None) is None
    assert "closed" in str(refusal("development", rules, passed, passed))
    assert "was read" in str(refusal("holdout", rules, passed, passed))


def test_a_measured_version_accepts_more_history_but_no_other_rules() -> None:
    rules = CONFIG.rules_of("turnaround")

    def changed(block: str, **values: Any) -> dict[str, Any]:
        return rules | {block: rules[block] | values}

    def answer(used: dict[str, Any], sample: Any = "development") -> str | None:
        stored = SimpleNamespace(rules=used, report={"verdict": {"result": "pass"}})
        return refusal(sample, rules, stored, None)

    longer = changed("validation", first_signal="2022-12-01")
    assert answer(longer) is None
    assert "run development again" in str(answer(longer, "holdout"))
    # Dropping the first years could turn a failure into a pass.
    assert "raise" in str(answer(changed("validation", first_signal="2015-01-01")))
    assert "raise" in str(answer(changed("rules", max_vs_high=-0.4)))
    assert "raise" in str(answer(changed("eligible", max_ttm_gap=0.5)))
    assert "raise" in str(answer(changed("validation", round_trip_cost=0.0)))


def test_a_mistyped_rule_fails() -> None:
    raw = CONFIG.model_dump(by_alias=True)
    raw["turnaround"]["min_grwth"] = 0.1
    with pytest.raises(ValidationError):
        StrategiesFile.model_validate(raw)


# --- storage (Postgres, rolled back) -------------------------------------------------------


def _postgres_up() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1 FROM strategy_validation LIMIT 1"))
        return True
    except Exception:
        return False


needs_db = pytest.mark.skipif(not _postgres_up(), reason="postgres not available")


@pytest.fixture
def session() -> Iterator[Session]:
    with engine.connect() as conn:
        outer = conn.begin()
        db = Session(bind=conn, join_transaction_mode="create_savepoint")
        try:
            yield db
        finally:
            db.close()
            outer.rollback()


@needs_db
def test_the_holdout_report_cannot_be_overwritten(session: Session) -> None:
    for number in (1, 2):
        save_strategy_validation(session, "test", 1, "development", {}, {"n": number})
    assert strategy_validation(session, "test", 1, "development").report == {"n": 2}
    save_strategy_validation(session, "test", 1, "holdout", {}, {})
    with pytest.raises(IntegrityError):
        save_strategy_validation(session, "test", 1, "holdout", {}, {})


@needs_db
def test_signals_of_other_days_stay(session: Session) -> None:
    item = CatalogInstrument(ticker="TESTSIG", yahoo="TESTSIG", name="Test")
    found = {upsert_instrument(session, item).id: [{"rule": "x"}]}
    first = datetime(2026, 12, 29, tzinfo=UTC).date()
    for day in (first, first + timedelta(days=1)):
        replace_strategy_signals(session, "test", 1, day, found, rules_hash="a")
    replace_strategy_signals(session, "test", 1, first + timedelta(days=1), {}, rules_hash="a")
    session.flush()
    query = text("SELECT as_of FROM strategy_signal WHERE strategy = 'test'")
    assert [row[0] for row in session.execute(query)] == [first]
    assert bar_series(session, list(found)) == {}
    assert strategy_rules_hashes(session, "test", 1) == {"a"}


@needs_db
def test_only_a_run_over_the_whole_universe_counts_as_a_price_run(session: Session) -> None:
    universe = upsert_universe(session, "testuni", None)
    session.flush()
    for number in range(2):
        item = CatalogInstrument(ticker=f"TESTRUN{number}", yahoo="X", name="Test")
        ensure_membership(session, universe.id, upsert_instrument(session, item).id)

    def run(hour: int, rows: int, status: str = "ok") -> datetime:
        started = datetime(2026, 12, 29, hour, tzinfo=UTC)
        extra = {"universe": "testuni"}
        session.add(
            JobRun(
                job_name="ingest_yahoo",
                started_at=started,
                status=status,
                rows_written=rows,
                extra=extra,
            )
        )
        session.flush()
        return started

    assert last_full_price_run(session, "testuni", bars_per_name=1000) is None
    full = run(10, 2500)
    run(12, 5)
    run(14, 2500, status="error")
    assert last_full_price_run(session, "testuni", bars_per_name=1000) == full
