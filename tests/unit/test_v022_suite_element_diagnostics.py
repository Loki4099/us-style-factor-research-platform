from __future__ import annotations

import uuid

import pytest

from style_rotation.v022.suite_element_diagnostics import (
    _asset_members,
    _research_direction,
)


def test_asset_members_preserve_exact_security_identity() -> None:
    first = uuid.uuid4()
    second = uuid.uuid4()

    assert _asset_members(
        {
            "members": [
                {"security_id": str(first), "security_key": "iwf"},
                {"security_id": str(second), "security_key": "iwd"},
            ]
        }
    ) == {first: "iwf", second: "iwd"}


@pytest.mark.parametrize(
    ("catalog_direction", "expected"),
    (
        ("higher_is_better", "positive"),
        ("higher_is_bullish", "positive"),
        ("lower_is_better", "negative"),
        ("higher_is_bearish", "negative"),
        ("not_applicable", "unsigned"),
    ),
)
def test_research_direction_maps_catalog_semantics(
    catalog_direction: str, expected: str
) -> None:
    assert _research_direction(catalog_direction) == expected


def test_unknown_research_direction_is_rejected() -> None:
    with pytest.raises(ValueError, match="no predictive research direction"):
        _research_direction("unknown")
