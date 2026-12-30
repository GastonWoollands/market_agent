"""Measure a strategy on stored history -> `strategy_validation` (Northstar §9).

The default run reads the development sample. `--holdout` reads the reserved results, once per
version, and needs a development run that passed. `--count` shows signals without any return.
"""

from __future__ import annotations

import argparse
import json
import logging
from collections import Counter
from typing import Any

from analytics.strategies.base import Eligibility
from analytics.strategies.config import load_strategies
from analytics.strategies.validation import Sample, StrategyStudy
from jobs.runtime import tracked_job
from jobs.strategy_data import build_strategies, load_strategy_data
from store.engine import session_scope
from store.repos import save_strategy_validation, strategy_validation

log = logging.getLogger("jobs.validate_strategy")
JOB_NAME = "validate_strategy"


class ValidationRefused(RuntimeError):
    """The run would break a validation rule."""


def _without_start(rules: dict[str, Any]) -> dict[str, Any]:
    validation = {k: v for k, v in rules["validation"].items() if k != "first_signal"}
    return rules | {"validation": validation}


def refusal(sample: Sample, rules: dict[str, Any], development: Any, holdout: Any) -> str | None:
    if holdout is not None:
        return f"the holdout of this version was read on {holdout.read_at:%Y-%m-%d}: it is closed"
    if development is not None and development.rules != rules:
        # An earlier start is more evidence under the same rules. A later one drops evidence.
        start, stored = (r["validation"]["first_signal"] for r in (rules, development.rules))
        if _without_start(development.rules) != _without_start(rules) or start > stored:
            return "the rules changed since this version was measured: raise `version`"
        if sample == "holdout":
            return "the sample starts earlier than the one measured: run development again"
    if sample == "holdout" and (
        development is None or development.report["verdict"]["result"] != "pass"
    ):
        return "the development sample has not passed"
    return None


def validate(name: str, *, sample: Sample, count_only: bool = False) -> dict[str, Any]:
    config = load_strategies()
    strategy = build_strategies(config)[name]
    rules = config.rules_of(name)
    with session_scope() as session:
        stored = {
            item: strategy_validation(session, name, strategy.version, item)
            for item in ("development", "holdout")
        }
        reason = refusal(sample, rules, stored["development"], stored["holdout"])
        if reason and not count_only:
            raise ValidationRefused(f"{name} v{strategy.version}: {reason}")
        data = load_strategy_data(session)
        study = StrategyStudy(
            strategy,
            Eligibility(config.eligible),
            config.validation,
            data.names,
            last_day=data.session_day,
        )
        signals = study.signals()
        if count_only:
            years = Counter(item.day.year for item in signals.items)
            return {"signals_by_year": dict(years), "left_out": dict(signals.out)}
        if not signals.pool or signals.pool[0] == 0:
            raise ValidationRefused(
                f"stored prices do not reach {config.validation.first_signal}: "
                "run `make update-full` and `make small-caps`"
            )
        report = study.report(signals, sample)
        save_strategy_validation(session, name, strategy.version, sample, rules, report)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure a strategy on stored history.")
    parser.add_argument("strategy", choices=sorted(build_strategies(load_strategies())))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--holdout", action="store_true", help="Read the reserved results, once.")
    group.add_argument("--count", action="store_true", help="Count signals; no returns, no write.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    sample: Sample = "holdout" if args.holdout else "development"
    try:
        if args.count:
            print(json.dumps(validate(args.strategy, sample=sample, count_only=True), indent=1))
            return
        with tracked_job(JOB_NAME) as run:
            report = validate(args.strategy, sample=sample)
            run.rows = 1
            run.extra = {"strategy": args.strategy, "sample": sample, "verdict": report["verdict"]}
    except ValidationRefused as exc:
        log.error("%s", exc)
        raise SystemExit(1) from None
    except Exception:
        log.exception("%s failed", JOB_NAME)
        raise SystemExit(1) from None
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
