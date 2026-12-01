"""Drop valuation members that stopped trading (delisted, acquired).

Run after `ingest_yahoo --universe valuation` and before `compute_valuation`. A member whose
last daily bar is older than the market's last STALE_SESSIONS sessions leaves the `valuation`
universe and loses its stored multiples, so Ideas never ranks a price that stopped moving.
Its history stays in the database. A monthly `ingest_sec --rebuild` may re-list a dead name;
the next prune drops it again.

Stale bars only mean "delisted" if the price run behind them was complete: `ingest_yahoo`
ends `ok` after a 429 or per-name errors, and `--resume` skips names that have bars. The job
refuses to delete anything unless the latest valuation price run was full, clean and recent.
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from analytics.price_freshness import STALE_SESSIONS, PriceFreshness
from jobs.runtime import tracked_job
from store.engine import session_scope
from store.repos import (
    delete_valuation_daily,
    drop_membership,
    instruments_in_universe,
    last_bar_dates,
    recent_job_runs,
    recent_session_dates,
    universe_by_name,
)

log = logging.getLogger("jobs.prune_valuation")
JOB_NAME = "prune_valuation"
UNIVERSE = "valuation"
CALENDAR_TICKER = "SPY"
# A broken price run (Yahoo down for days) would make everyone look stale. Past this share of
# the universe the job stops and asks the operator instead of emptying Ideas.
MAX_PRUNE_SHARE = 0.05
PRICE_JOB = "ingest_yahoo"
# The nightly chain runs Yahoo, then prune; a longer gap means the bars may be a day stale.
MAX_PRICE_RUN_AGE = timedelta(hours=36)


@dataclass(frozen=True)
class PriceRun:
    """What `job_run` says about one `ingest_yahoo --universe valuation` run."""

    status: str
    finished_at: datetime | None
    failures: int
    resume: bool


def price_run_issue(run: PriceRun | None, now: datetime) -> str | None:
    """Why the stored bars cannot prove a name stopped trading, or None when they can."""
    if run is None:
        return "no valuation price run recorded: run ingest_yahoo --universe valuation"
    if run.status != "ok" or run.finished_at is None:
        return f"the latest valuation price run is {run.status}: rerun it"
    if run.resume:
        return "the latest valuation price run was --resume, which skips names that have bars"
    if run.failures:
        return f"the latest valuation price run had {run.failures} failures: rerun it"
    if now - run.finished_at > MAX_PRICE_RUN_AGE:
        return "the latest valuation price run is over 36 h old: rerun it"
    return None


def latest_price_run(session) -> PriceRun | None:
    for row in recent_job_runs(session, PRICE_JOB):
        extra = row.extra or {}
        if extra.get("universe") != UNIVERSE:
            continue
        failures = extra.get("failures") or []
        return PriceRun(
            status=row.status,
            finished_at=row.finished_at,
            failures=len(failures) if isinstance(failures, list) else int(failures),
            resume=bool(extra.get("resume")),
        )
    return None


def prune(*, dry_run: bool = False) -> dict[str, object]:
    with session_scope() as session:
        issue = price_run_issue(latest_price_run(session), datetime.now(UTC))
        if issue is not None:
            raise RuntimeError(f"not pruning: {issue}")
        sessions = recent_session_dates(session, CALENDAR_TICKER, limit=STALE_SESSIONS * 2)
        freshness = PriceFreshness.from_sessions(sessions)
        if freshness is None:
            raise RuntimeError(f"no {CALENDAR_TICKER} bars: run ingest_yahoo first")
        universe = universe_by_name(session, UNIVERSE)
        if universe is None:
            raise RuntimeError("valuation universe is empty — run ingest_sec first")
        members = instruments_in_universe(session, UNIVERSE)
        last_bars = last_bar_dates(session, [item.id for item in members])
        stale_ids = set(freshness.stale_ids({item.id: last_bars.get(item.id) for item in members}))
        stale = [item for item in members if item.id in stale_ids]
        if len(stale) > MAX_PRUNE_SHARE * len(members):
            raise RuntimeError(
                f"{len(stale)} of {len(members)} members look stale (cutoff {freshness.cutoff}):"
                " check the Yahoo valuation run before pruning"
            )
        removed = [
            {"ticker": item.ticker, "last_bar": last_bars[item.id].isoformat()} for item in stale
        ]
        cleared = 0
        if not dry_run:
            for item in stale:
                drop_membership(session, universe.id, item.id)
            cleared = delete_valuation_daily(session, [item.id for item in stale])
    return {
        "removed": removed,
        "members": len(members) - (0 if dry_run else len(removed)),
        "cleared": cleared,
        "cutoff": freshness.cutoff.isoformat(),
        "dry_run": dry_run,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Drop valuation members whose last daily bar is older than the market's."
    )
    parser.add_argument("--dry-run", action="store_true", help="List the names; change nothing.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        with tracked_job(JOB_NAME) as run:
            result = prune(dry_run=args.dry_run)
            run.rows = len(result["removed"])  # type: ignore[arg-type]
            run.extra = result
            log.info(
                "prune_valuation cutoff=%s removed=%s members=%s cleared=%s%s",
                result["cutoff"],
                [f"{item['ticker']}@{item['last_bar']}" for item in result["removed"]],  # type: ignore[union-attr]
                result["members"],
                result["cleared"],
                " (dry run)" if args.dry_run else "",
            )
    except Exception:
        log.exception("prune_valuation failed")
        raise SystemExit(1) from None


if __name__ == "__main__":
    sys.exit(main())
