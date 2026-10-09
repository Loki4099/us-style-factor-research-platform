"""Development checks of the migration gates against the existing offline candidate DB."""

import json
import os
from copy import deepcopy
from pathlib import Path

import pytest
from activate_v030_canonical_histories import activate
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration


@pytest.fixture
def runtime():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("explicit local candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    e = create_engine(cfg["database_url"], hide_parameters=True)
    yield e, Path(cfg["output_root"]) / "asset-data"
    e.dispose()


def qualified():
    return [
        json.loads(p.read_bytes())
        for p in sorted(Path("reports/v0.30/p1/unified-migration/staged").glob("*.json"))
        if json.loads(p.read_bytes()).get("status") == "qualified"
    ]


def test_current_alias_head_is_rejected_and_catalog_stays_immutable(runtime):
    engine, _ = runtime
    item = qualified()[0]
    a, b = item["alias_listing_sid"], item["canonical_listing_sid"]
    with engine.connect() as c:
        transaction = c.begin()
        try:
            assert (
                c.scalar(
                    text(
                        "SELECT canonical_listing_sid FROM catalog.listing_identity_resolution "
                        "WHERE alias_listing_sid=:a"
                    ),
                    dict(a=a),
                )
                is not None
            )
            old = dict(
                c.execute(
                    text(
                        "SELECT * FROM data.asset_dimension_head WHERE listing_sid=:b AND "
                        "dimension_key='market_daily_bar'"
                    ),
                    dict(b=b),
                )
                .mappings()
                .one()
            )
            old["listing_sid"] = a
            with (
                pytest.raises(DBAPIError, match="retired_listing_cannot_own_current_head"),
                c.begin_nested(),
            ):
                c.execute(
                    text(
                        "INSERT INTO data.asset_dimension_head SELECT * FROM "
                        "jsonb_populate_record(NULL::data.asset_dimension_head,"
                        "CAST(:doc AS jsonb))"
                    ),
                    dict(doc=json.dumps(old, default=str)),
                )
            with (
                pytest.raises(DBAPIError, match="immutable_record_cannot_be_mutated"),
                c.begin_nested(),
            ):
                c.execute(
                    text("UPDATE catalog.listing SET valid_from=valid_from WHERE listing_sid=:a"),
                    dict(a=a),
                )
        finally:
            transaction.rollback()


def test_changed_head_aborts_before_any_current_head_switch(runtime):
    engine, root = runtime
    items = deepcopy(qualified()[:2])
    changed = items[1]["canonical_listing_sid"]
    items[1]["expected_heads"][changed]["generation"] += 1
    with engine.connect() as c:
        before = c.execute(
            text(
                "SELECT listing_sid,dataset_revision_id,generation FROM "
                "data.asset_dimension_head ORDER BY listing_sid"
            )
        ).all()
    with pytest.raises(
        ValueError,
        match="migration_expected_head_changed|identity_migration_requires_stopped_client_and_worker",
    ):
        activate(engine, root, items)
    with engine.connect() as c:
        after = c.execute(
            text(
                "SELECT listing_sid,dataset_revision_id,generation FROM "
                "data.asset_dimension_head ORDER BY listing_sid"
            )
        ).all()
    assert before == after
