import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.ingestion.fixed_membership import (
    fixed_membership_current,
    publish_fixed_membership_head,
)
from style_rotation.data.membership_history import pin_membership
from style_rotation.data.production import PRODUCTION_LANES

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("key", ["cn_etf_style9_plus_star1", "cn_etf_industry6", "us_etf_exact20"])
def test_published_etf_timeline_is_complete_and_republication_is_noop(key):
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"], hide_parameters=True)
    try:
        lane = PRODUCTION_LANES[key]
        pool = AssetPoolService(engine).resolve(
            profile="research_backtest", activation_channel=lane.research_source_channel
        )
        assert fixed_membership_current(engine, pool)
        ref = pin_membership(engine, pool.universe_definition_id)
        assert ref.membership_revision_id == pool.membership_revision_id
        assert min(i.effective_from for i in ref.intervals) == ref.coverage_start
        with engine.connect() as c:
            before = c.execute(
                text(
                    "SELECT membership_revision_id,generation FROM "
                    "data.universe_membership_head WHERE universe_definition_id=:u"
                ),
                dict(u=pool.universe_definition_id),
            ).one()
        assert publish_fixed_membership_head(engine, lane)["status"] == "unchanged"
        with engine.connect() as c:
            after = c.execute(
                text(
                    "SELECT membership_revision_id,generation FROM "
                    "data.universe_membership_head WHERE universe_definition_id=:u"
                ),
                dict(u=pool.universe_definition_id),
            ).one()
        assert before == after
    finally:
        engine.dispose()
