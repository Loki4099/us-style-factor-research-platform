import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.investment_scope import InvestmentScope, ProductInvestmentScopes
from style_rotation.data.unified import UnifiedAssetData

pytestmark = pytest.mark.integration


def test_product_scopes_are_durable_and_cannot_change_in_place():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    svc = ProductInvestmentScopes(engine)
    with engine.connect() as c:
        ids = list(
            c.execute(
                text(
                    "SELECT deployed_product_version_id FROM product.deployment WHE"
                    "RE lifecycle_state='active'"
                )
            ).scalars()
        )
        sid = c.scalar(text("SELECT security_sid FROM catalog.security LIMIT 1"))
    assert len(ids) == 15
    for version in ids:
        scope = svc.load(version)
        assert svc.adopt_legacy(version) == scope
        with pytest.raises(ValueError, match="immutable"):
            svc.save(version, InvestmentScope("manual_members", security_sids=(sid,)))
    engine.dispose()


def test_shared_asset_read_uses_existing_revision_bytes():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    with engine.connect() as c:
        row = c.execute(
            text(
                "SELECT h.listing_sid,h.dataset_revision_id FROM data.asset_dim"
                "ension_head h JOIN catalog.listing l USING(listing_sid) WHERE "
                "l.market_key='CN' ORDER BY listing_sid LIMIT 1"
            )
        ).one()
    svc = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
    ref = svc.reference(row.listing_sid, "market_daily_bar")
    assert ref.dataset_revision_id == row.dataset_revision_id
    values = svc.read(ref)
    assert not values.empty and values.session_date.min() < values.session_date.max()
    engine.dispose()
