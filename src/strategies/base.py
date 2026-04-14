"""Strategy plugin definitions for exploit-oriented execution."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class StrategySpec:
    strategy_id: str
    title: str
    instructions: str
