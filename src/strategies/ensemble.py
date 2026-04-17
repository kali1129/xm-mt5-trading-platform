"""Deterministic ensemble of baseline strategies."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence

from common.models import FeatureSnapshot
from strategies.base import BaseStrategy, StrategyDecision, StrategyDirection
from strategies.breakout_volatility import BreakoutVolatilityStrategy
from strategies.ema_rsi_trend import EMARSITrendStrategy


@dataclass(frozen=True, slots=True)
class EnsembleConfig:
    """Configuration for the deterministic ensemble layer."""

    mode: str = "consensus"
    weights: dict[str, float] = field(
        default_factory=lambda: {
            "ema_rsi_trend": 1.0,
            "breakout_volatility": 1.0,
        }
    )

    @classmethod
    def from_mapping(cls, data: Mapping[str, object] | None = None) -> "EnsembleConfig":
        payload = dict(data or {})
        raw_weights = payload.get("weights")
        weights: dict[str, float]
        if isinstance(raw_weights, Mapping):
            weights = {str(key): float(value) for key, value in raw_weights.items()}
        else:
            weights = {
                "ema_rsi_trend": 1.0,
                "breakout_volatility": 1.0,
            }
        return cls(
            mode=str(payload.get("mode", "consensus")).lower(),
            weights=weights,
        )


class EnsembleStrategy(BaseStrategy):
    """Aggregate multiple deterministic strategies into one bounded decision."""

    name = "ensemble"

    def __init__(
        self,
        strategies: Sequence[BaseStrategy],
        config: EnsembleConfig | None = None,
    ) -> None:
        if not strategies:
            raise ValueError("EnsembleStrategy requires at least one child strategy.")
        self.strategies = list(strategies)
        self.config = config or EnsembleConfig()

    @classmethod
    def from_mapping(
        cls,
        data: Mapping[str, object] | None = None,
        *,
        fast_period: int = 5,
        slow_period: int = 20,
    ) -> "EnsembleStrategy":
        payload = dict(data or {})
        config = EnsembleConfig.from_mapping(payload)
        ema_config = payload.get("ema_rsi_trend")
        breakout_config = payload.get("breakout_volatility")
        strategies: list[BaseStrategy] = [
            EMARSITrendStrategy.from_mapping(
                ema_config if isinstance(ema_config, Mapping) else None,
                fast_period=fast_period,
                slow_period=slow_period,
            ),
            BreakoutVolatilityStrategy.from_mapping(
                breakout_config if isinstance(breakout_config, Mapping) else None
            ),
        ]
        return cls(strategies=strategies, config=config)

    def evaluate(self, snapshot: FeatureSnapshot) -> StrategyDecision:
        child_decisions = [strategy.evaluate(snapshot) for strategy in self.strategies]
        votes = {
            StrategyDirection.LONG: 0.0,
            StrategyDirection.SHORT: 0.0,
            StrategyDirection.FLAT: 0.0,
        }
        child_summaries: list[str] = []
        rationale_codes: list[str] = []

        for decision in child_decisions:
            weight = self.config.weights.get(decision.strategy_name, 1.0)
            votes[decision.direction] += weight
            child_summaries.append(f"{decision.strategy_name}:{decision.direction.value}")
            for code in decision.rationale_codes:
                rationale_codes.append(f"{decision.strategy_name.upper()}__{code}")

        actionable_count = sum(
            1 for decision in child_decisions if decision.direction != StrategyDirection.FLAT
        )
        common_confidence = {
            "mode": self.config.mode,
            "child_summary": "|".join(child_summaries),
            "votes_long": round(votes[StrategyDirection.LONG], 4),
            "votes_short": round(votes[StrategyDirection.SHORT], 4),
            "votes_flat": round(votes[StrategyDirection.FLAT], 4),
        }

        if actionable_count == 0:
            return self.flat(
                "ALL_STRATEGIES_FLAT",
                *rationale_codes,
                confidence_info={**common_confidence, "score": 0.0},
            )

        if votes[StrategyDirection.LONG] > 0.0 and votes[StrategyDirection.SHORT] > 0.0:
            return self.flat(
                "ENSEMBLE_CONFLICT",
                *rationale_codes,
                confidence_info={**common_confidence, "score": 0.0},
            )

        if self.config.mode == "consensus" and actionable_count != len(self.strategies):
            return self.flat(
                "CONSENSUS_NOT_REACHED",
                *rationale_codes,
                confidence_info={**common_confidence, "score": 0.0},
            )

        if votes[StrategyDirection.LONG] > votes[StrategyDirection.SHORT]:
            total_actionable_weight = votes[StrategyDirection.LONG] + votes[StrategyDirection.SHORT]
            score = self.bounded_score(votes[StrategyDirection.LONG] / max(total_actionable_weight, 1.0))
            return self.long(
                "ENSEMBLE_LONG",
                *rationale_codes,
                confidence_info={**common_confidence, "score": score},
            )

        if votes[StrategyDirection.SHORT] > votes[StrategyDirection.LONG]:
            total_actionable_weight = votes[StrategyDirection.LONG] + votes[StrategyDirection.SHORT]
            score = self.bounded_score(votes[StrategyDirection.SHORT] / max(total_actionable_weight, 1.0))
            return self.short(
                "ENSEMBLE_SHORT",
                *rationale_codes,
                confidence_info={**common_confidence, "score": score},
            )

        return self.flat(
            "ENSEMBLE_NEUTRAL",
            *rationale_codes,
            confidence_info={**common_confidence, "score": 0.0},
        )
