"""Read the actual full historical member selection without old pool filtering."""

import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.asset_selection import resolve_asset_selection
from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.unified import UnifiedAssetData

pytestmark = pytest.mark.integration


def test_full_historical_selection_joins_asset_master_not_legacy_usable_list():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    try:
        assets = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
        pool = AssetPoolService(engine).resolve(
            profile="research_backtest", activation_channel="research_us_stock_sp500_historical"
        )
        ref = assets.membership_reference(pool.universe_definition_id)
        result = resolve_asset_selection(
            assets,
            InvestmentScope("historical_pool", ref.universe_id),
            start=ref.coverage_start,
            end=ref.coverage_end,
            membership_reference=ref,
        )
        ids = set(result.timeline.security_sids)
        assert ids == {
            i.security_sid for i in ref.timeline(start=ref.coverage_start, end=ref.coverage_end)
        }
        assert ids - pool.available_security_sids
        with engine.connect() as c:
            masters = set(c.execute(text("SELECT security_sid FROM catalog.security")).scalars())
            listed = set(
                c.execute(text("SELECT DISTINCT security_sid FROM catalog.listing")).scalars()
            )
        assert set(result.missing_master) == ids - masters
        assert set(result.missing_listing) == ids - listed
        assert not result.missing_master
        assert result.missing_listing
    finally:
        engine.dispose()


def test_production_and_research_sp500_resolve_identical_historical_reference():
    from style_rotation.data.universe_identity import membership_universe

    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    try:
        assets = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
        research = AssetPoolService(engine).resolve(
            profile="research_backtest", activation_channel="research_us_stock_sp500_historical"
        )
        current_id = assets.universe_id("sp500_current_production")
        current = AssetPoolService(engine).resolve(
            profile="production_current", activation_channel="production_us_stock_sp500_current"
        )
        assert current.universe_definition_id == current_id
        assert current_id != research.universe_definition_id
        canonical = membership_universe(assets, current)
        assert canonical == research.universe_definition_id
        ref = assets.membership_reference(canonical)
        assert ref == assets.membership_reference(membership_universe(assets, research))
        with engine.connect() as c:
            assert (
                c.scalar(
                    text(
                        "SELECT count(*) FROM data.universe_membership_head "
                        "WHERE universe_definition_id=:id"
                    ),
                    dict(id=current_id),
                )
                == 0
            )
        # A bridge resolves the original evidence; it does not create a second head.
        assert len(ref.timeline(start=ref.coverage_start, end=ref.coverage_end)) > 500
        # The production adapter resolves the same canonical historical evidence.
        # Repaired metadata must not be asserted to remain missing forever.
        from types import SimpleNamespace

        from style_rotation.experiment.framework_session import FrameworkDraft
        from style_rotation.experiment.framework_snapshot import build_framework_snapshot
        from tests.unit.test_v025_framework_inputs import draft as sample_draft

        document = sample_draft()
        source = dict(
            activation_channel=current.activation_channel,
            selection=dict(mode="all_pool", subject_keys=[]),
        )
        document["investment"] = source
        document["branches"][0]["signals"]["sources"][0].update(source)
        service = SimpleNamespace(
            pools=AssetPoolService(engine),
            contexts=SimpleNamespace(_unified_assets=assets),
            data_root=assets.data_root,
        )
        snapshot = build_framework_snapshot(
            service, FrameworkDraft(selection=document), profile="production_current"
        )
        selected = snapshot.investment("investment").qualification.selection
        assert selected.membership_reference == ref
        assert set(selected.security_sids) == {
            i.security_sid for i in ref.timeline(start=selected.start, end=selected.end)
        }
    finally:
        engine.dispose()
