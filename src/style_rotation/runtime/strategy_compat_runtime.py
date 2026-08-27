"""Compatibility import for the current cross-sectional Top-K implementation.

New runtime code must import :mod:`style_rotation.strategy.cross_section_topk`.
This module remains temporarily available only for frozen migration evidence and
will be removed with the other v0.22 import shims in WP3.
"""

from style_rotation.strategy.cross_section_topk import (
    DefenseVariant,
    RankedAsset,
    StrategyAssetInput,
    StrategyUnitRiskTarget,
    StrategyVariant,
    TargetPosition,
    TopKDecision,
    UnitRiskPosition,
    build_cross_section_topk_decision,
    build_unit_risk_topk_target,
    resolve_defense_budget,
)

__all__ = [
    "DefenseVariant",
    "RankedAsset",
    "StrategyAssetInput",
    "StrategyUnitRiskTarget",
    "StrategyVariant",
    "TargetPosition",
    "TopKDecision",
    "UnitRiskPosition",
    "build_cross_section_topk_decision",
    "build_unit_risk_topk_target",
    "resolve_defense_budget",
]
