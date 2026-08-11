from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

StrategyVariant = Literal[
    "cross_section_rank_top_k_parity",
    "cross_section_rank_top_k_large_cap_parity",
]
DefenseVariant = Literal["none", "fixed20_defense", "ma200_tiered_defense"]


@dataclass(frozen=True, slots=True)
class RankedAsset:
    asset_key: str
    model_score: Decimal | None
    eligible: bool = True
    sector_key: str | None = None
    previously_held: bool = False


@dataclass(frozen=True, slots=True)
class TargetPosition:
    asset_key: str
    model_score: Decimal
    rank: int
    slot_share: Decimal
    target_weight: Decimal
    retained_by_buffer: bool


@dataclass(frozen=True, slots=True)
class TopKDecision:
    status: Literal["accepted", "failed"]
    reason_code: str | None
    eligible_count: int
    rankable_count: int
    coverage_ratio: Decimal
    positions: tuple[TargetPosition, ...]
    risk_budget: Decimal
    defense_budget: Decimal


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
    """Execute the published v0.22 cross-sectional Strategy contract.

    This implementation intentionally owns its ranking and allocation code.  The
    v0.21 calculator is an Oracle used while producing migration Evidence, not a
    runtime dependency of the new Strategy layer.
    """

    if variant_key == "cross_section_rank_top_k_parity":
        minimum_eligible = 2
        if target_k not in {1, 2, 3} or selection_buffer != "none":
            raise ValueError("ETF Top-K parameters violate the published Strategy Variant")
        etf_half_universe_limit = True
    elif variant_key == "cross_section_rank_top_k_large_cap_parity":
        minimum_eligible = 100 if research_mode == "formal" else 50
        if target_k not in {10, 20} or selection_buffer != "half_k":
            raise ValueError(
                "Large-cap Top-K parameters violate the published Strategy Variant"
            )
        etf_half_universe_limit = False
    else:
        raise ValueError(f"Unknown v0.22 Strategy Variant: {variant_key}")
    if sector_cap != "none":
        raise ValueError("M5 parity Strategy Variants require sector_cap=none")
    if target_k < 1 or not Decimal(0) <= defense_budget <= Decimal(1):
        raise ValueError("K and defense budget are invalid")

    eligible = tuple(asset for asset in assets if asset.eligible)
    rankable = tuple(
        asset
        for asset in eligible
        if asset.model_score is not None and asset.model_score.is_finite()
    )
    coverage = (
        Decimal(len(rankable)) / Decimal(len(eligible)) if eligible else Decimal(0)
    )
    reason: str | None = None
    if len(eligible) < minimum_eligible:
        reason = "eligible_count_below_minimum"
    elif coverage < Decimal("0.9"):
        reason = "rankable_coverage_below_90_percent"
    elif len(rankable) < target_k:
        reason = "rankable_count_below_k"
    elif etf_half_universe_limit and target_k > len(rankable) // 2:
        reason = "etf_k_exceeds_half_rankable"
    if reason is not None:
        return _failed_decision(reason, eligible, rankable, coverage, defense_budget)

    ranks = _competition_ranks(rankable)
    retained = {
        asset.asset_key
        for asset in rankable
        if selection_buffer == "half_k"
        and asset.previously_held
        and ranks[asset.asset_key] <= target_k + target_k // 2
    }
    priority = sorted(
        rankable,
        key=lambda asset: (
            0 if asset.asset_key in retained else 1,
            # Preserve the v0.21 ordering boundary exactly.  Historical normalized
            # scores were sorted through binary64 before exact Decimal tie groups
            # were formed; changing this during migration can swap a K-boundary
            # asset even though both displayed scores look tied.
            -float(_finite_score(asset)),
            asset.asset_key,
        ),
    )

    allocations: dict[str, Decimal] = {}
    remaining = Decimal(target_k)
    offset = 0
    while offset < len(priority) and remaining > 0:
        first = priority[offset]
        group_key = (first.asset_key in retained, _finite_score(first))
        boundary = offset + 1
        while boundary < len(priority):
            candidate = priority[boundary]
            if (candidate.asset_key in retained, _finite_score(candidate)) != group_key:
                break
            boundary += 1
        group = priority[offset:boundary]
        group_slots = min(remaining, Decimal(len(group)))
        share = group_slots / Decimal(len(group))
        for asset in group:
            allocations[asset.asset_key] = share
        remaining -= group_slots
        offset = boundary

    slot_residual = Decimal(target_k) - sum(allocations.values(), Decimal(0))
    if allocations and abs(slot_residual) <= Decimal("1e-18"):
        allocations[min(allocations)] += slot_residual
    if sum(allocations.values(), Decimal(0)) != Decimal(target_k):
        return _failed_decision(
            "allocation_did_not_fill_k_slots",
            eligible,
            rankable,
            coverage,
            defense_budget,
        )

    risk_budget = Decimal(1) - defense_budget
    weights = {
        asset_key: risk_budget * slots / Decimal(target_k)
        for asset_key, slots in allocations.items()
    }
    weight_residual = risk_budget - sum(weights.values(), Decimal(0))
    if weights and abs(weight_residual) <= Decimal("1e-18"):
        weights[min(weights)] += weight_residual
    positions = tuple(
        TargetPosition(
            asset_key=asset.asset_key,
            model_score=_finite_score(asset),
            rank=ranks[asset.asset_key],
            slot_share=allocations[asset.asset_key],
            target_weight=weights[asset.asset_key],
            retained_by_buffer=asset.asset_key in retained,
        )
        for asset in sorted(rankable, key=lambda item: item.asset_key)
        if asset.asset_key in allocations
    )
    return TopKDecision(
        status="accepted",
        reason_code=None,
        eligible_count=len(eligible),
        rankable_count=len(rankable),
        coverage_ratio=coverage,
        positions=positions,
        risk_budget=risk_budget,
        defense_budget=defense_budget,
    )


def resolve_defense_budget(
    variant_key: DefenseVariant,
    *,
    spy_close: Decimal | None = None,
    spy_sma200: Decimal | None = None,
) -> Decimal:
    if variant_key == "none":
        return Decimal(0)
    if variant_key == "fixed20_defense":
        return Decimal("0.2")
    if variant_key != "ma200_tiered_defense":
        raise ValueError(f"Unknown v0.22 Defense Variant: {variant_key}")
    if spy_close is None or spy_sma200 is None or spy_sma200 <= 0:
        raise ValueError("ma200_tiered_defense requires SPY and SMA200")
    distance = spy_close / spy_sma200 - Decimal(1)
    if distance > Decimal("0.02"):
        return Decimal(0)
    if distance < Decimal("-0.02"):
        return Decimal("0.4")
    return Decimal("0.2")


def _failed_decision(
    reason: str,
    eligible: tuple[RankedAsset, ...],
    rankable: tuple[RankedAsset, ...],
    coverage: Decimal,
    defense_budget: Decimal,
) -> TopKDecision:
    return TopKDecision(
        status="failed",
        reason_code=reason,
        eligible_count=len(eligible),
        rankable_count=len(rankable),
        coverage_ratio=coverage,
        positions=(),
        risk_budget=Decimal(1) - defense_budget,
        defense_budget=defense_budget,
    )


def _competition_ranks(assets: tuple[RankedAsset, ...]) -> dict[str, int]:
    score_counts: dict[Decimal, int] = {}
    for asset in assets:
        score = _finite_score(asset)
        score_counts[score] = score_counts.get(score, 0) + 1
    rank_by_score: dict[Decimal, int] = {}
    next_rank = 1
    for score in sorted(score_counts, reverse=True):
        rank_by_score[score] = next_rank
        next_rank += score_counts[score]
    return {asset.asset_key: rank_by_score[_finite_score(asset)] for asset in assets}


def _finite_score(asset: RankedAsset) -> Decimal:
    if asset.model_score is None or not asset.model_score.is_finite():
        raise ValueError("Internal ranking requires a finite score")
    return asset.model_score
