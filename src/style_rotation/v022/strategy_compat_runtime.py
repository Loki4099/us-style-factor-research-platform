from __future__ import annotations

from decimal import Decimal
from typing import Literal

from style_rotation.strategy.v021_topk import (
    Family,
    RankedAsset,
    TopKDecision,
    build_topk_decision,
    internal_timing_defense_budget,
)

StrategyVariant = Literal[
    "cross_section_rank_top_k_parity",
    "cross_section_rank_top_k_large_cap_parity",
]
DefenseVariant = Literal["none", "fixed20_defense", "ma200_tiered_defense"]


def build_cross_section_topk_decision(
    assets: tuple[RankedAsset, ...],
    *,
    variant_key: StrategyVariant,
    target_k: int,
    research_mode: Literal["formal", "exploratory"],
    selection_buffer: Literal["none", "half_k"],
    sector_cap: Literal["none", "pit_30_percent"],
    defense_budget: Decimal,
) -> TopKDecision:
    family: Family
    if variant_key == "cross_section_rank_top_k_parity":
        family = "multi_etf_top_k"
        if target_k not in {1, 2, 3} or selection_buffer != "none":
            raise ValueError("ETF Top-K parameters violate the published Strategy Variant")
    elif variant_key == "cross_section_rank_top_k_large_cap_parity":
        family = "us_large_cap_top_k"
        if target_k not in {10, 20} or selection_buffer != "half_k":
            raise ValueError(
                "Large-cap Top-K parameters violate the published Strategy Variant"
            )
    else:
        raise ValueError(f"Unknown v0.22 Strategy Variant: {variant_key}")
    if sector_cap != "none":
        raise ValueError("M5 parity Strategy Variants require sector_cap=none")
    return build_topk_decision(
        assets,
        family=family,
        target_k=target_k,
        research_mode=research_mode,
        selection_buffer=selection_buffer,
        sector_cap=sector_cap,
        defense_budget=defense_budget,
    )


def resolve_defense_budget(
    variant_key: DefenseVariant,
    *,
    spy_close: Decimal | None = None,
    spy_sma200: Decimal | None = None,
) -> Decimal:
    if variant_key == "none":
        return Decimal()
    if variant_key == "fixed20_defense":
        return Decimal("0.2")
    if variant_key == "ma200_tiered_defense":
        return internal_timing_defense_budget(
            spy_close=spy_close,
            spy_sma200=spy_sma200,
        )
    raise ValueError(f"Unknown v0.22 Defense Variant: {variant_key}")
