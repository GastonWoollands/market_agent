"""Did a strategy's names do better than similar ones? (Northstar §9, "Strategy validation")

On every month end the strategy reads the names as they were known. A new match is bought at
the next close and held for a fixed number of sessions. It is compared with every eligible
name of the same sector and size on the same day, and with the names that only look alike
(for Turnaround: just as fallen, without the turn in revenue).
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Literal

import numpy as np

from analytics.strategies.base import Eligibility, Strategy
from analytics.strategies.config import ValidationRules
from analytics.strategies.history import NameHistory

Sample = Literal["development", "holdout"]
SIZES = 3
STOPPED_AFTER_DAYS = 10
BIG_FALL = -0.5
SEED = 20261230


@dataclass(frozen=True)
class Outcome:
    ret: float  # after costs
    worst: float  # lowest point on the way, from the entry

    @property
    def doubled(self) -> bool:
        return self.ret >= 1.0

    @property
    def fell(self) -> bool:
        return self.worst <= BIG_FALL


@dataclass(frozen=True)
class Peer:
    name: NameHistory
    sector: str
    size: int
    lookalike: bool


@dataclass
class Signal:
    name: NameHistory
    day: date
    similar: list[NameHistory]
    lookalikes: list[NameHistory]


@dataclass
class Signals:
    items: list[Signal] = field(default_factory=list)
    out: Counter[str] = field(default_factory=Counter)
    pool: list[int] = field(default_factory=list)


class StrategyStudy:
    def __init__(
        self,
        strategy: Strategy,
        eligibility: Eligibility,
        rules: ValidationRules,
        names: Sequence[NameHistory],
        *,
        last_day: date,
    ) -> None:
        self._strategy = strategy
        self._eligibility = eligibility
        self._rules = rules
        self._names = names
        self._last_day = last_day

    def signals(self) -> Signals:
        """Counts only: no return is computed here, so it is safe to look at while building."""
        found = Signals()
        last_seen: dict[int, date] = {}
        for day in month_ends(self._rules.first_signal, self._last_day):
            pool, matched = self._read(day, found.out)
            found.pool.append(len(pool))
            fresh = [
                peer
                for peer in pool
                if peer.name.instrument_id in matched
                and self._is_new(last_seen.get(peer.name.instrument_id), day)
            ]
            others = [peer for peer in pool if peer.name.instrument_id not in matched]
            for peer in fresh:
                last_seen[peer.name.instrument_id] = day
                found.items.append(
                    Signal(
                        peer.name,
                        day,
                        similar=self._similar(peer, others),
                        lookalikes=[item.name for item in others if item.lookalike],
                    )
                )
        return found

    def report(self, signals: Signals, sample: Sample) -> dict[str, Any]:
        horizons = {
            label: self._horizon(signals.items, sessions, sample)
            for label, sessions in self._rules.horizons.items()
        }
        return {
            "sample": sample,
            "first_signal": self._rules.first_signal.isoformat(),
            "holdout_from": self._rules.holdout_from.isoformat(),
            "data_to": self._last_day.isoformat(),
            "eligible_names_per_month": int(np.median(signals.pool)) if signals.pool else 0,
            "horizons": horizons,
            "verdict": self._verdict(horizons.get(self._rules.passes.horizon)),
        }

    def _is_new(self, seen: date | None, day: date) -> bool:
        return seen is None or (day - seen).days >= self._rules.repeat_after_days

    def _read(self, day: date, out: Counter[str]) -> tuple[list[Peer], set[int]]:
        eligible = []
        for name in self._names:
            snap = name.on(day)
            gap = self._eligibility.gap(snap)
            if gap is not None or snap is None:
                out[gap or "short_history"] += 1
                continue
            eligible.append((name, snap))
        caps = sorted(snap.market_cap or 0.0 for _name, snap in eligible)
        edges = [caps[len(caps) * step // SIZES] for step in range(1, SIZES)] if caps else []
        pool = [
            Peer(
                name,
                snap.sector or "",
                bisect_right(edges, snap.market_cap or 0.0),
                self._strategy.lookalike(snap),
            )
            for name, snap in eligible
        ]
        matched = {n.instrument_id for n, snap in eligible if self._strategy.matches(snap)}
        return pool, matched

    def _similar(self, peer: Peer, others: Sequence[Peer]) -> list[NameHistory]:
        same_size = [item for item in others if item.size == peer.size]
        both = [item.name for item in same_size if item.sector == peer.sector]
        return both if len(both) >= self._rules.min_peers else [item.name for item in same_size]

    def _horizon(self, items: Sequence[Signal], sessions: int, sample: Sample) -> dict[str, Any]:
        own: list[Outcome] = []
        similar: list[list[Outcome]] = []
        alike: list[list[Outcome]] = []
        names = set()
        for item in items:
            outcome = self._outcome(item.name, item.day, sessions, sample)
            peers = self._outcomes(item.similar, item.day, sessions, sample)
            if outcome is None or not peers:
                continue
            own.append(outcome)
            similar.append(peers)
            alike.append(self._outcomes(item.lookalikes, item.day, sessions, sample))
            names.add(item.name.instrument_id)
        if not own:
            return {"signals": 0, "names": 0}
        paired = [(item, group) for item, group in zip(own, alike, strict=True) if group]
        return {
            "signals": len(own),
            "names": len(names),
            "strategy": _summary([[item] for item in own]),
            "similar": _summary(similar),
            # Only the signals that have lookalikes, on both sides.
            "lookalikes": _summary([group for _item, group in paired]),
            "strategy_vs_lookalikes": _summary([[item] for item, _group in paired]),
            "lookalike_signals": len(paired),
            "p_value": self._p_value(own, similar),
        }

    def _outcomes(
        self, names: Sequence[NameHistory], day: date, sessions: int, sample: Sample
    ) -> list[Outcome]:
        found = (self._outcome(name, day, sessions, sample) for name in names)
        return [item for item in found if item is not None]

    def _outcome(
        self, name: NameHistory, day: date, sessions: int, sample: Sample
    ) -> Outcome | None:
        """Development holds results that end before the holdout; the holdout holds the rest."""
        days, adj = name.bars.days, name.bars.adj
        entry = bisect_right(days, day)
        if entry >= len(days):
            return None
        end = entry + sessions
        # About 252 sessions a year. A name that stopped trading is closed at its last price.
        due = days[end] if end < len(days) else days[entry] + timedelta(days=sessions * 365 // 252)
        if due > self._last_day:
            return None
        if (due < self._rules.holdout_from) != (sample == "development"):
            return None
        if end >= len(days) and (self._last_day - days[-1]).days <= STOPPED_AFTER_DAYS:
            return None  # still trading, its newest bar is only missing
        path = adj[entry : min(end, len(days) - 1) + 1]
        if path[0] <= 0:
            return None
        return Outcome(
            ret=float(path[-1] / path[0]) - 1.0 - self._rules.round_trip_cost,
            worst=float(path.min() / path[0]) - 1.0,
        )

    def _p_value(self, own: Sequence[Outcome], similar: Sequence[Sequence[Outcome]]) -> float:
        """How often one random similar name per signal does as well on average."""
        rng = np.random.default_rng(SEED)
        draws = np.zeros(self._rules.draws)
        for group in similar:
            draws += rng.choice(np.array([item.ret for item in group]), size=self._rules.draws)
        reached = int((draws / len(own) >= np.mean([item.ret for item in own])).sum())
        return round((reached + 1) / (self._rules.draws + 1), 4)

    def _verdict(self, result: dict[str, Any] | None) -> dict[str, Any]:
        rules = self._rules.passes
        if result is None or result["signals"] < rules.min_signals:
            return {"result": "too_few", "signals": 0 if result is None else result["signals"]}
        own, similar, alike = result["strategy"], result["similar"], result["lookalikes"]
        tests = {
            "beats_similar": own["mean"] > similar["mean"]
            and result["p_value"] <= rules.max_p_value,
            "beats_lookalikes": bool(alike)
            and result["strategy_vs_lookalikes"]["mean"] > alike["mean"],
            "falls_no_more": own["fell_half"] <= similar["fell_half"] + rules.max_extra_fall_rate,
        }
        return {"result": "pass" if all(tests.values()) else "fail", "tests": tests}


def month_ends(first: date, last: date) -> list[date]:
    out = []
    year, month = first.year, first.month
    while True:
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        day = date(year, month, 1) - timedelta(days=1)
        if day > last:
            return out
        out.append(day)


def _summary(groups: Sequence[Sequence[Outcome]]) -> dict[str, float]:
    """Each signal weighs the same, however many names it is compared with."""
    if not groups:
        return {}
    weights = np.concatenate([np.full(len(group), 1.0 / len(group)) for group in groups])
    weights /= weights.sum()
    items = [item for group in groups for item in group]
    returns = np.array([item.ret for item in items])
    order = np.argsort(returns)
    median = returns[order][np.searchsorted(np.cumsum(weights[order]), 0.5)]
    return {
        "mean": round(float(returns @ weights), 4),
        "median": round(float(median), 4),
        "gained": round(float((returns > 0) @ weights), 4),
        "doubled": round(float(np.array([item.doubled for item in items]) @ weights), 4),
        "fell_half": round(float(np.array([item.fell for item in items]) @ weights), 4),
    }
