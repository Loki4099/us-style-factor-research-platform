from __future__ import annotations

import os

import pytest
from sqlalchemy import text

from style_rotation.persistence.database import reset_database
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.v023.aggregation_v2 import (
    AggregationV2CompileRequest,
    publish_aggregation_v2_catalog,
    publish_compiled_aggregation_v2,
)
from style_rotation.v023.factor_library_api import FeaturePackCompileRequest
from style_rotation.v023.publication import (
    publish_compiled_feature_selection,
    publish_compiled_signal_view,
    publish_factor_library_and_packs,
)
from style_rotation.v023.signal_views import SignalViewCompileRequest, SignedViewStep

pytestmark = pytest.mark.integration
DATABASE_URL = os.getenv("STYLE_ROTATION_TEST_DATABASE_URL")


@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_factor_library_and_feature_packs_are_published_with_lineage() -> None:
    assert DATABASE_URL is not None
    reset_database(DATABASE_URL, "style_rotation_test", "test")
    engine = create_postgres_engine(DATABASE_URL)

    first_library, first_packs = publish_factor_library_and_packs(engine)
    second_library, second_packs = publish_factor_library_and_packs(engine)

    assert first_library.reused is False
    assert first_packs.reused is False
    assert second_library.reused is True
    assert second_packs.reused is True
    assert first_library.artifact_id == second_library.artifact_id
    assert first_packs.artifact_id == second_packs.artifact_id
    with engine.connect() as connection:
        dependency = (
            connection.execute(
                text(
                    "SELECT depends_on_artifact_id,role,ordinal "
                    "FROM lineage.artifact_dependency WHERE artifact_id=:artifact"
                ),
                {"artifact": first_packs.artifact_id},
            )
            .mappings()
            .one()
        )
    assert dependency == {
        "depends_on_artifact_id": first_library.artifact_id,
        "role": "factor_library",
        "ordinal": 0,
    }


@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_compiled_feature_selection_is_explicit_and_idempotent() -> None:
    assert DATABASE_URL is not None
    reset_database(DATABASE_URL, "style_rotation_test", "test")
    engine = create_postgres_engine(DATABASE_URL)
    library, packs = publish_factor_library_and_packs(engine)
    request = FeaturePackCompileRequest(
        asset_type="stock",
        pack_keys=("core_technical_28", "market_context_19"),
        broadcast_context=True,
    )

    first = publish_compiled_feature_selection(engine, request)
    second = publish_compiled_feature_selection(engine, request)

    assert first.reused is False
    assert second.reused is True
    assert first.artifact_id == second.artifact_id
    with engine.connect() as connection:
        dependencies = list(
            connection.execute(
                text(
                    "SELECT depends_on_artifact_id,role,ordinal "
                    "FROM lineage.artifact_dependency WHERE artifact_id=:artifact "
                    "ORDER BY role,ordinal"
                ),
                {"artifact": first.artifact_id},
            ).mappings()
        )
    assert dependencies == [
        {
            "depends_on_artifact_id": library.artifact_id,
            "role": "factor_library",
            "ordinal": 0,
        },
        {
            "depends_on_artifact_id": packs.artifact_id,
            "role": "feature_pack_catalog",
            "ordinal": 0,
        },
    ]


@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_compiled_signal_view_depends_on_exact_feature_selection() -> None:
    assert DATABASE_URL is not None
    reset_database(DATABASE_URL, "style_rotation_test", "test")
    engine = create_postgres_engine(DATABASE_URL)
    library, _packs = publish_factor_library_and_packs(engine)
    selection_request = FeaturePackCompileRequest(
        asset_type="stock",
        pack_keys=("core_technical_28", "market_context_19"),
        broadcast_context=True,
    )
    selection = publish_compiled_feature_selection(engine, selection_request)
    signal_request = SignalViewCompileRequest(
        definition_id="context.RSP_SPY_REL_LOGRET_63",
        asset_type="stock",
        asset_context_fingerprint="f" * 64,
        transforms=(SignedViewStep(direction=-1),),
        broadcast_context=True,
    )

    first = publish_compiled_signal_view(
        engine,
        signal_request,
        feature_selection_request=selection_request,
    )
    second = publish_compiled_signal_view(
        engine,
        signal_request,
        feature_selection_request=selection_request,
    )

    assert first.reused is False
    assert second.reused is True
    with engine.connect() as connection:
        dependencies = list(
            connection.execute(
                text(
                    "SELECT depends_on_artifact_id,role FROM lineage.artifact_dependency "
                    "WHERE artifact_id=:artifact ORDER BY role"
                ),
                {"artifact": first.artifact_id},
            ).mappings()
        )
    assert dependencies == [
        {
            "depends_on_artifact_id": selection.artifact_id,
            "role": "compiled_feature_selection",
        },
        {
            "depends_on_artifact_id": library.artifact_id,
            "role": "factor_library",
        },
    ]


@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_aggregation_v2_catalog_and_compiled_spec_are_idempotent() -> None:
    assert DATABASE_URL is not None
    reset_database(DATABASE_URL, "style_rotation_test", "test")
    engine = create_postgres_engine(DATABASE_URL)
    publish_factor_library_and_packs(engine)
    selection_request = FeaturePackCompileRequest(
        asset_type="stock",
        pack_keys=("stock_research_196",),
    )
    selection = publish_compiled_feature_selection(engine, selection_request)
    catalog = publish_aggregation_v2_catalog(engine)
    request = AggregationV2CompileRequest(
        asset_type="stock",
        family_key="ridge_cross_sectional_regression",
        target_key="forward_rank_h5",
        training_preset_key="expanding_daily_ridge_v1",
    )

    first = publish_compiled_aggregation_v2(
        engine,
        request,
        feature_selection_request=selection_request,
    )
    second = publish_compiled_aggregation_v2(
        engine,
        request,
        feature_selection_request=selection_request,
    )

    assert first.reused is False
    assert second.reused is True
    with engine.connect() as connection:
        dependencies = list(
            connection.execute(
                text(
                    "SELECT depends_on_artifact_id,role FROM lineage.artifact_dependency "
                    "WHERE artifact_id=:artifact ORDER BY role"
                ),
                {"artifact": first.artifact_id},
            ).mappings()
        )
    assert dependencies == [
        {
            "depends_on_artifact_id": catalog.artifact_id,
            "role": "aggregation_v2_catalog",
        },
        {
            "depends_on_artifact_id": selection.artifact_id,
            "role": "compiled_feature_selection",
        },
    ]
