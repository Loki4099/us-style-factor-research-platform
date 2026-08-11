from __future__ import annotations

from decimal import Decimal

import pytest

from style_rotation.v022.strategy_compat_runtime import (
    RankedAsset,
    build_cross_section_topk_decision,
    resolve_defense_budget,
)


def test_etf_and_large_cap_variants_preserve_their_distinct_parameter_contracts() -> None:
    etfs = tuple(
        RankedAsset(f"etf_{index}", Decimal(5 - index)) for index in range(4)
    )
    etf = build_cross_section_topk_decision(
        etfs,
        variant_key="cross_section_rank_top_k_parity",
        target_k=2,
        research_mode="formal",
        selection_buffer="none",
        sector_cap="none",
        defense_budget=Decimal("0.2"),
    )
    assert etf.status == "accepted"
    assert [item.asset_key for item in etf.positions] == ["etf_0", "etf_1"]
    assert [item.target_weight for item in etf.positions] == [
        Decimal("0.4"),
        Decimal("0.4"),
    ]

    equities = tuple(
        RankedAsset(f"stock_{index:03d}", Decimal(100 - index))
        for index in range(100)
    )
    large_cap = build_cross_section_topk_decision(
        equities,
        variant_key="cross_section_rank_top_k_large_cap_parity",
        target_k=10,
        research_mode="formal",
        selection_buffer="half_k",
        sector_cap="none",
        defense_budget=Decimal(),
    )
    assert large_cap.status == "accepted"
    assert len(large_cap.positions) == 10
    assert sum((item.target_weight for item in large_cap.positions), Decimal()) == 1


def test_strategy_variants_fail_closed_on_cross_context_parameters() -> None:
    assets = tuple(
        RankedAsset(f"etf_{index}", Decimal(5 - index)) for index in range(4)
    )
    with pytest.raises(ValueError, match="ETF Top-K parameters"):
        build_cross_section_topk_decision(
            assets,
            variant_key="cross_section_rank_top_k_parity",
            target_k=2,
            research_mode="formal",
            selection_buffer="half_k",
            sector_cap="none",
            defense_budget=Decimal(),
        )


def test_none_fixed20_and_ma200_tiers_are_exact_at_the_boundaries() -> None:
    assert resolve_defense_budget("none") == Decimal(0)
    assert resolve_defense_budget("fixed20_defense") == Decimal("0.2")
    assert resolve_defense_budget(
        "ma200_tiered_defense", spy_close=Decimal("103"), spy_sma200=Decimal("100")
    ) == Decimal(0)
    assert resolve_defense_budget(
        "ma200_tiered_defense", spy_close=Decimal("102"), spy_sma200=Decimal("100")
    ) == Decimal("0.2")
    assert resolve_defense_budget(
        "ma200_tiered_defense", spy_close=Decimal("98"), spy_sma200=Decimal("100")
    ) == Decimal("0.2")
    assert resolve_defense_budget(
        "ma200_tiered_defense", spy_close=Decimal("97"), spy_sma200=Decimal("100")
    ) == Decimal("0.4")
    with pytest.raises(ValueError, match="requires SPY"):
        resolve_defense_budget("ma200_tiered_defense")


def test_binary64_score_collision_uses_asset_key_as_frozen_tie_break() -> None:
    assets = tuple(
        RankedAsset(f"high_{index:03d}", Decimal(100 - index))
        for index in range(9)
    ) + (
        RankedAsset("qcom", Decimal("0.4732510288065843621399176955")),
        RankedAsset("mstr", Decimal("0.4732510288065843621399176953")),
    ) + tuple(
        RankedAsset(f"low_{index:03d}", Decimal(-index - 1))
        for index in range(90)
    )
    decision = build_cross_section_topk_decision(
        assets,
        variant_key="cross_section_rank_top_k_large_cap_parity",
        target_k=10,
        research_mode="formal",
        selection_buffer="half_k",
        sector_cap="none",
        defense_budget=Decimal(0),
    )

    assert decision.status == "accepted"
    assert "mstr" in {item.asset_key for item in decision.positions}
    assert "qcom" not in {item.asset_key for item in decision.positions}
