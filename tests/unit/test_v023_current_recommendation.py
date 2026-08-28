from decimal import Decimal
from uuid import uuid4

import pytest

from style_rotation.product.current_recommendation import (
    RecommendationMember,
    validate_recommendation_members,
)


def _risk(ordinal: int, rank: int, weight: str, *, selected: bool = True):
    return RecommendationMember(
        ordinal,
        "risk",
        uuid4(),
        f"asset_{rank}",
        uuid4(),
        uuid4(),
        rank,
        Decimal(rank),
        selected,
        False,
        Decimal(weight),
    )


def _reserve(ordinal: int, weight: str):
    return RecommendationMember(
        ordinal,
        "reserve",
        None,
        "__reserve__",
        None,
        None,
        None,
        None,
        Decimal(weight) > 0,
        False,
        Decimal(weight),
    )


def test_recommendation_members_freeze_full_ranking_and_exact_target_sum() -> None:
    members = (
        _risk(0, 1, "0.45"),
        _risk(1, 2, "0.45"),
        _risk(2, 3, "0", selected=False),
        _reserve(3, "0.10"),
    )

    validate_recommendation_members(members)


def test_recommendation_members_reject_missing_rank_or_weight_drift() -> None:
    with pytest.raises(ValueError, match="ranks"):
        validate_recommendation_members(
            (_risk(0, 1, "0.5"), _risk(1, 3, "0.4"), _reserve(2, "0.1"))
        )
    with pytest.raises(ValueError, match="sum exactly"):
        validate_recommendation_members((_risk(0, 1, "0.8"), _reserve(1, "0.1")))
