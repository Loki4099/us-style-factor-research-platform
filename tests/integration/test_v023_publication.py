from __future__ import annotations

import os

import pytest
from sqlalchemy import text

from style_rotation.persistence.database import reset_database
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.v023.factor_library_api import FeaturePackCompileRequest
from style_rotation.v023.publication import (
    publish_compiled_feature_selection,
    publish_factor_library_and_packs,
)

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
