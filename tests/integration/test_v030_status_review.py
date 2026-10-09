import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.status_review import review_member_status
from style_rotation.data.unified import UnifiedAssetData

pytestmark = pytest.mark.integration


def test_status_review_includes_members_absent_from_all_legacy_state_rows():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    try:
        assets = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
        pools = AssetPoolService(engine)
        pool = pools.resolve(
            profile="research_backtest", activation_channel="research_us_stock_sp500_historical"
        )
        with engine.connect() as c:
            before = c.execute(
                text(
                    "SELECT security_sid,status_revision_id,generation "
                    "FROM data.asset_status_head ORDER BY security_sid"
                )
            ).all()
        first = review_member_status(engine, assets, pool)
        production = pools.resolve(
            profile="production_current", activation_channel="production_us_stock_sp500_current"
        )
        assert first == review_member_status(engine, assets, production)
        assert first == review_member_status(engine, assets, pool)
        priced = [r for r in first["gaps"] if r["has_direct_price_head"]]
        assert priced and all(r["legacy_state_rows"] == 0 for r in priced)
        assert first["inventory_only"] and not first["trading_permission_inferred"]
        assert first["summary"]["missing_status_identities"] == len(first["gaps"])
        with engine.connect() as c:
            after = c.execute(
                text(
                    "SELECT security_sid,status_revision_id,generation "
                    "FROM data.asset_status_head ORDER BY security_sid"
                )
            ).all()
        assert after == before
    finally:
        engine.dispose()
