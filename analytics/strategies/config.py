"""Typed `config/strategies.yaml`. A mistyped key must fail: it would change a rule silently."""

from __future__ import annotations

import json
from datetime import date
from functools import lru_cache
from hashlib import sha256
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from yaml import safe_load

from store.settings import CONFIG_DIR


class _Rules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TurnaroundRules(_Rules):
    version: int
    max_vs_high: float
    min_growth: float
    max_growth: float
    min_falling_quarters: int
    min_margin_change: float
    min_cash_flow: float


class EligibleRules(_Rules):
    min_sessions: int
    max_bar_age_days: int
    max_quarter_age_days: int
    min_traded_value_usd: float
    exclude_sectors: tuple[str, ...]
    max_ttm_gap: float


class PassRules(_Rules):
    horizon: str
    min_signals: int
    max_p_value: float
    max_extra_fall_rate: float


class ValidationRules(_Rules):
    holdout_from: date
    first_signal: date
    horizons: dict[str, int]
    repeat_after_days: int
    round_trip_cost: float
    min_peers: int
    draws: int
    passes: PassRules = Field(alias="pass")


class StrategiesFile(_Rules):
    turnaround: TurnaroundRules
    eligible: EligibleRules
    validation: ValidationRules

    def rules_hash(self, name: str) -> str:
        """Fingerprint of what decides a signal."""
        text = json.dumps(self.rules_of(name) | {"validation": None}, sort_keys=True)
        return sha256(text.encode()).hexdigest()[:16]

    def rules_of(self, name: str) -> dict[str, Any]:
        """Everything a stored result depends on."""
        return {
            "rules": getattr(self, name).model_dump(mode="json"),
            "eligible": self.eligible.model_dump(mode="json"),
            "validation": self.validation.model_dump(mode="json"),
        }


@lru_cache
def load_strategies() -> StrategiesFile:
    with (CONFIG_DIR / "strategies.yaml").open(encoding="utf-8") as handle:
        return StrategiesFile.model_validate(safe_load(handle))
