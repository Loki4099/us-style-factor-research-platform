from __future__ import annotations

from datetime import date
from uuid import UUID

import pytest

from style_rotation.factor.feature_packs import compile_feature_pack_selection
from style_rotation.v023.factor_materialization import FactorMaterializationRequest


def test_graph_materialization_request_preserves_order_and_asset_identity() -> None:
    selection = compile_feature_pack_selection(
        ("core_technical_28",),
        asset_type="etf",
    )
    request = FactorMaterializationRequest(
        dataset_publication_id=UUID(int=1),
        asset_ids=(UUID(int=2), UUID(int=3)),
        asset_type=selection.asset_type,
        definition_ids=selection.ordered_definition_ids,
        evaluation_start=date(2007, 1, 1),
        evaluation_end=date(2026, 6, 30),
    )

    assert request.definition_ids == selection.ordered_definition_ids
    assert request.asset_type == "etf"


def test_factor_materialization_request_rejects_duplicate_assets() -> None:
    with pytest.raises(ValueError, match="asset IDs must be unique"):
        FactorMaterializationRequest(
            dataset_publication_id=UUID(int=1),
            asset_ids=(UUID(int=2), UUID(int=2)),
            asset_type="etf",
            definition_ids=("core.total_return.w5",),
            evaluation_start=date(2007, 1, 1),
            evaluation_end=date(2026, 6, 30),
        )
