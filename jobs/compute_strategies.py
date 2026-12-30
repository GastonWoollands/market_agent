"""Today's names of every strategy -> `strategy_signal`, with the numbers behind each rule."""

from __future__ import annotations

import logging
from collections import Counter

from analytics.strategies.base import Eligibility
from analytics.strategies.config import load_strategies
from jobs.runtime import tracked_job
from jobs.strategy_data import build_strategies, load_strategy_data
from store.engine import session_scope
from store.repos import replace_strategy_signals, strategy_rules_hashes

log = logging.getLogger("jobs.compute_strategies")
JOB_NAME = "compute_strategies"


def compute() -> dict[str, object]:
    config = load_strategies()
    eligibility = Eligibility(config.eligible)
    out: Counter[str] = Counter()
    counts: dict[str, int] = {}
    with session_scope() as session:
        data = load_strategy_data(session)
        as_of = data.session_day
        snaps = []
        for name in data.names:
            snap = name.on(as_of)
            gap = eligibility.gap(snap)
            if gap is not None or snap is None:
                out[gap or "short_history"] += 1
            else:
                snaps.append((name.instrument_id, snap))
        for strategy in build_strategies(config).values():
            rules_hash = config.rules_hash(strategy.name)
            if strategy_rules_hashes(session, strategy.name, strategy.version) - {rules_hash}:
                raise RuntimeError(
                    f"The rules of {strategy.name} v{strategy.version} changed: raise `version`"
                )
            found = {
                instrument_id: [check.as_json() for check in strategy.checks(snap)]
                for instrument_id, snap in snaps
                if strategy.matches(snap)
            }
            replace_strategy_signals(
                session, strategy.name, strategy.version, as_of, found, rules_hash=rules_hash
            )
            counts[strategy.name] = len(found)
    return {
        "as_of": as_of.isoformat(),
        "eligible": len(snaps),
        "signals": counts,
        "left_out": dict(out),
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        with tracked_job(JOB_NAME) as run:
            result = compute()
            run.rows = sum(result["signals"].values())  # type: ignore[union-attr]
            run.extra = result
            log.info("%s %s", JOB_NAME, result)
    except Exception:
        log.exception("%s failed", JOB_NAME)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
