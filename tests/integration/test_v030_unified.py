import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.data.unified import UnifiedAssetData

pytestmark = pytest.mark.integration


def test_asset_head_preserves_pinned_history_and_rejects_truncation():
    """All head mutations are enclosed in a rollback-only transaction."""
    from contextlib import contextmanager

    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    try:
        pool = AssetPoolService(engine).resolve(
            profile="research_backtest",
            activation_channel=PRODUCTION_LANES["us_etf_exact20"].research_source_channel,
        )
        listing = pool.asset_states[0].listing_sid
        with engine.connect() as c:
            listing = (
                c.scalar(
                    text(
                        "SELECT canonical_listing_sid FROM catalog.listing_identity_resolution "
                        "WHERE alias_listing_sid=:id"
                    ),
                    dict(id=listing),
                )
                or listing
            )
            current = c.scalar(
                text(
                    "SELECT dataset_revision_id FROM data.asset_dimension_head WHERE "
                    "listing_sid=:id AND dimension_key='market_daily_bar'"
                ),
                dict(id=listing),
            )
        assert current is not None
        with engine.connect() as c:
            transaction = c.begin()
            try:

                class Sandbox:
                    url = engine.url
                    dialect = engine.dialect

                    @contextmanager
                    def connect(self):
                        yield c

                    @contextmanager
                    def begin(self):
                        with c.begin_nested():
                            yield c

                prior = c.scalar(
                    text(
                        "SELECT b.dataset_revision_id FROM data.asset_pool_release p "
                        "JOIN data.asset_pool_data_binding b USING(data_binding_set_id) "
                        "WHERE p.activation_channel=:channel AND p.coverage_end<:day "
                        "AND b.dataset_role='valuation_market' ORDER BY p.coverage_end DESC, "
                        "p.knowledge_cutoff_at DESC LIMIT 1"
                    ),
                    dict(channel=pool.activation_channel, day=pool.coverage_end),
                )
                assert prior is not None
                c.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                    dict(key=f"asset:market_daily_bar:{listing}"),
                )
                c.execute(
                    text(
                        "DELETE FROM data.asset_dimension_head WHERE listing_sid=:id "
                        "AND dimension_key='market_daily_bar'"
                    ),
                    dict(id=listing),
                )
                svc = UnifiedAssetData(
                    Sandbox(), Path(cfg["output_root"]) / "asset-data", historical_assembly=True
                )
                pinned = svc.publish_market(listing, prior, expected_generation=0)
                original = svc.read(pinned)
                svc.publish_market(listing, current, expected_generation=1)
                head = svc.reference(listing, "market_daily_bar")
                assert head.dataset_revision_id == current
                assert svc.read(head).session_date.max() > original.session_date.max()
                assert svc.read(pinned).equals(original)
                with pytest.raises(ValueError, match="generation_conflict"):
                    svc.publish_market(listing, prior, expected_generation=1)
                with pytest.raises(ValueError, match="cannot_be_truncated"):
                    svc.publish_market(listing, prior, expected_generation=2)
                assert svc.reference(listing, "market_daily_bar") == head
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


def test_corrected_membership_head_and_identity_reconciliation():
    from datetime import date
    from uuid import UUID

    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    svc = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
    universe = UUID("25a42f6f-758e-5a23-aacc-58bb4a2bbb87")
    day = date(2026, 9, 28)
    fixed = svc.membership(universe, as_of=day)
    old = svc.membership(
        universe, as_of=day, revision_id=UUID("5ee692f2-cc0a-59e9-9b11-5a0052f8a712")
    )
    assert len(fixed["security_sids"]) == 503
    assert len(old["security_sids"]) == 496
    assert "e9d6af5d-8c33-5697-9d9c-57ed828c87ac" in fixed["security_sids"]
    assert "a0adc90b-7d63-5012-96e1-8e7c1d7ac528" not in fixed["security_sids"]
    before = svc.membership(universe, as_of=date(2026, 8, 26))
    before_old = svc.membership(
        universe, as_of=date(2026, 8, 26), revision_id=UUID(old["membership_revision_id"])
    )
    assert before["security_sids"] == before_old["security_sids"]
    result = svc.reconcile_membership(
        UUID(fixed["membership_revision_id"]),
        UUID("8ef394a1-0068-5085-8b8a-236b26d2512d"),
        start=day,
        end=day,
    )
    assert result["result"] == "matched" and result["differences"] == []
    from datetime import timedelta

    reference = svc.membership_reference(universe)
    with pytest.raises(ValueError, match="outside_evidence_window"):
        svc.membership(universe, as_of=reference.coverage_end + timedelta(days=1))
    engine.dispose()
