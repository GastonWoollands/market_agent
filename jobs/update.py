"""Operator-triggered update: runs the stored-data jobs in order.

`python -m jobs.update` is the quick refresh; `--full` adds the backup, filings and
the valuation chain. Each step is an ordinary job that writes its own `job_run` row.
"""

from __future__ import annotations

import argparse
import fcntl
import logging
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from store.engine import session_scope

log = logging.getLogger("jobs.update")
ROOT = Path(__file__).resolve().parent.parent
LOG_FILE = ROOT / "data" / "logs" / "update.log"
LOCK_FILE = ROOT / "data" / "logs" / "update.lock"
# Own folder: rotation must never reach a dump the operator made by hand.
BACKUP_DIR = ROOT / "data" / "backups" / "auto"
BACKUPS_KEPT = 7


class Status(StrEnum):
    OK = "ok"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class Step:
    """One job. `needs` are the steps whose failure would make this one compute on old inputs."""

    name: str
    label: str
    args: tuple[str, ...]
    needs: tuple[str, ...] = ()
    full_only: bool = False

    def command(self) -> list[str]:
        return [sys.executable, "-m", *self.args]


@dataclass(frozen=True)
class StepResult:
    step: Step
    status: Status
    seconds: float = 0.0
    blocked_by: tuple[str, ...] = ()


STEPS: tuple[Step, ...] = (
    Step("tape", "Index and sector prices", ("jobs.ingest_yahoo",)),
    Step("watchlist", "Watchlist prices", ("jobs.ingest_yahoo", "--universe", "watchlist")),
    Step("fred", "Rates and macro", ("jobs.ingest_fred",)),
    Step("regime", "Macro regime", ("jobs.compute_regime",), needs=("fred",)),
    Step("intraday", "Intraday bars", ("jobs.ingest_intraday",)),
    Step("polymarket", "Polymarket odds", ("jobs.ingest_polymarket",)),
    Step("kalshi", "Kalshi odds", ("jobs.ingest_kalshi",)),
    Step("news", "News", ("jobs.ingest_news",)),
    Step("finnhub_news", "Company news", ("jobs.ingest_finnhub_news",)),
    Step("fed_rss", "Fed releases", ("jobs.ingest_fed_rss",)),
    Step("calendar", "Event calendar", ("jobs.ingest_calendar",)),
    Step("cboe", "Market put/call", ("jobs.ingest_cboe",), needs=("tape",)),
    Step("dynamics", "Rotation", ("jobs.compute_dynamics",), needs=("tape",)),
    Step("sec", "SEC filings", ("jobs.ingest_sec",), full_only=True),
    Step(
        "prices",
        "Prices of every company",
        ("jobs.ingest_yahoo", "--universe", "valuation"),
        full_only=True,
    ),
    Step("foreign", "Foreign listings", ("jobs.ingest_foreign",), full_only=True),
    Step(
        "prune",
        "Universe cleanup",
        ("jobs.prune_valuation",),
        needs=("sec", "prices"),
        full_only=True,
    ),
    # Stored filings stay valid when SEC fails, so valuation only needs the prices.
    Step("valuation", "Valuation", ("jobs.compute_valuation",), needs=("prices",), full_only=True),
    Step("quant", "Quant metrics", ("jobs.compute_quant",), needs=("valuation",), full_only=True),
    Step("scores", "Idea scores", ("jobs.compute_scores",), needs=("quant",), full_only=True),
    Step("profile", "Company sectors", ("jobs.ingest_sec_profile", "--resume"), full_only=True),
    Step("risk", "Risk", ("jobs.compute_risk",), needs=("prices",), full_only=True),
    Step("credit", "Credit", ("jobs.compute_credit",), needs=("prices", "fred"), full_only=True),
    Step("cftc", "Futures positioning", ("jobs.ingest_cftc",), full_only=True),
    Step("finra", "Short interest", ("jobs.ingest_finra",), full_only=True),
    Step("options", "Options", ("jobs.ingest_options",), needs=("tape", "fred"), full_only=True),
    Step("estimates", "Estimate revisions", ("jobs.ingest_estimates",), full_only=True),
    Step(
        "pack",
        "Outlook evidence pack",
        ("jobs.build_pack",),
        needs=("tape", "watchlist", "fred", "regime"),
    ),
)


class BackupStore:
    """Dumps the database before a full run and keeps the newest few."""

    def __init__(self, directory: Path = BACKUP_DIR, keep: int = BACKUPS_KEPT) -> None:
        self._directory = directory
        self._keep = keep

    def command(self, now: datetime) -> list[str]:
        target = self._directory / f"market_agent_{now:%Y%m%dT%H%M%SZ}.dump"
        return ["bash", str(ROOT / "scripts" / "pg_dump.sh"), str(target)]

    def rotate(self) -> list[Path]:
        old = sorted(self._directory.glob("market_agent_*.dump"), reverse=True)[self._keep :]
        for path in old:
            path.unlink()
        return old


Execute = Callable[[Sequence[str]], int]


class UpdateRun:
    """Runs steps in order; one failure never stops the steps that do not depend on it."""

    def __init__(self, steps: Sequence[Step], execute: Execute) -> None:
        self._steps = steps
        self._execute = execute

    def results(self) -> Iterator[StepResult]:
        broken: set[str] = set()
        for step in self._steps:
            blocked_by = tuple(name for name in step.needs if name in broken)
            if blocked_by:
                broken.add(step.name)
                yield StepResult(step, Status.SKIPPED, blocked_by=blocked_by)
                continue
            started = time.monotonic()
            code = self._execute(step.command())
            if code != 0:
                broken.add(step.name)
            status = Status.OK if code == 0 else Status.FAILED
            yield StepResult(step, status, time.monotonic() - started)


def select_steps(*, full: bool) -> tuple[Step, ...]:
    return tuple(step for step in STEPS if full or not step.full_only)


@contextmanager
def single_run(path: Path = LOCK_FILE) -> Iterator[None]:
    """The OS drops the lock when the process ends, so a crash never leaves it stuck."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another update is already running.") from None
        yield


@contextmanager
def keep_awake() -> Iterator[None]:
    """A Mac that idles to sleep pauses the run for hours. Closing the lid still sleeps it."""
    if sys.platform != "darwin":
        yield
        return
    process = subprocess.Popen(["caffeinate", "-i"])
    try:
        yield
    finally:
        process.terminate()
        process.wait()


def check_database() -> None:
    try:
        with session_scope() as session:
            session.execute(text("select 1"))
    except OperationalError:
        raise RuntimeError("Postgres does not answer. Open Docker and run `make db`.") from None


def report(result: StepResult) -> None:
    detail = f"{result.seconds:.0f}s"
    if result.status is Status.SKIPPED:
        detail = f"needs {', '.join(result.blocked_by)}"
    log.info("%-8s %-26s %s", result.status, result.step.label, detail)


def update(*, full: bool) -> list[StepResult]:
    with LOG_FILE.open("w") as output:

        def execute(command: Sequence[str]) -> int:
            output.write(f"\n$ {' '.join(command)}\n")
            output.flush()
            return subprocess.run(
                command, cwd=ROOT, stdout=output, stderr=subprocess.STDOUT, check=False
            ).returncode

        if full:
            backups = BackupStore()
            if execute(backups.command(datetime.now(UTC))) != 0:
                # The full run rewrites membership and scores: do not start without a copy.
                raise RuntimeError(f"Backup failed, nothing was updated. See {LOG_FILE}")
            backups.rotate()
            log.info("%-8s %s", Status.OK, "Backup")
        results = []
        for result in UpdateRun(select_steps(full=full), execute).results():
            report(result)
            results.append(result)
        return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Update stored data (operator-triggered).")
    parser.add_argument(
        "--full",
        action="store_true",
        help="Also back up, read SEC filings and recompute every company (about 30 min).",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        with single_run(), keep_awake():
            check_database()
            results = update(full=args.full)
    except RuntimeError as exc:
        log.error("%s", exc)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        log.error("Stopped. Finished steps are saved; run it again to complete the update.")
        raise SystemExit(130) from None
    missed = [result for result in results if result.status is not Status.OK]
    if missed:
        log.error(
            "\n%s of %s steps did not finish. Details: %s", len(missed), len(results), LOG_FILE
        )
        raise SystemExit(1)
    log.info("\nAll %s steps finished.", len(results))


if __name__ == "__main__":
    main()
