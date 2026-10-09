"""Validate the real candidate release without changing its active head."""

import json
import os
from datetime import date
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import create_engine, text

from style_rotation.config.current_release import current_contract_component_sha256
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.data.revision.reader import DatasetReadRequest, DatasetRevisionReader
from style_rotation.experiment.execution_constraints import (
    ExecutionConstraintIndex,
    can_enter,
    can_exit,
)

pytestmark = pytest.mark.integration


def test_materialized_historical_release_is_readable_and_preserves_exit_rules():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    report = Path("reports/v0.30/p1/historical-release-20260930.json")
    if not report.exists():
        pytest.skip("reviewed historical release not yet materialized")
    result = json.loads(report.read_bytes())
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    try:
        pool = AssetPoolService(engine).resolve(
            profile="research_backtest",
            activation_channel=PRODUCTION_LANES["us_stock_sp500"].research_source_channel,
            asset_pool_revision_id=UUID(result["revision"]),
        )
        plan = json.loads(Path("reports/v0.30/p1/historical-state-plan-20260930.json").read_bytes())
        original = AssetPoolService(engine).resolve(
            profile="research_backtest",
            activation_channel=PRODUCTION_LANES["us_stock_sp500"].research_source_channel,
            asset_pool_revision_id=UUID(plan["prior_release"]),
        )
        assert pool.lifecycle_events == original.lifecycle_events
        assert pool.coverage_end == date(2026, 9, 28)
        assert len(pool.asset_states) == 1312
        sid = "6655defe-b1ec-5735-b58f-e4c0bda4b0f8"  # BLDR
        states = tuple(s for s in pool.asset_states if str(s.security_sid) == sid)
        index = ExecutionConstraintIndex({sid: states}, {}, {}, None, None)
        assert can_enter(index, sid, date(2026, 9, 18))
        assert not can_enter(index, sid, date(2026, 9, 21))
        assert can_exit(index, sid, date(2026, 9, 21))
        reader = DatasetRevisionReader(
            engine, data_contract_sha256=current_contract_component_sha256("data_contracts")
        )
        binding = pool.binding("valuation_market")
        frame = reader.read(
            dataset_revision_id=binding.dataset_revision_id,
            revision_fingerprint=binding.revision_fingerprint,
            data_root=Path(cfg["output_root"]) / "asset-data",
            request=DatasetReadRequest(
                start=date(2026, 9, 21),
                end=pool.coverage_end,
                subject_keys=(str(states[-1].listing_sid),),
            ),
        ).frame
        assert len(frame) == 6 and frame.close_as_traded.gt(0).all()
        with engine.connect() as c:
            assert (
                c.scalar(text("SELECT count(*) FROM ops.collection_gap WHERE status='blocked'"))
                >= 119
            )
            constraint = c.scalar(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname='ck_research_asset_state_interval_usable_data_requires_member'"
                )
            )
            assert "historical_member_exit_holding_only" in constraint
    finally:
        engine.dispose()


def test_automatic_continuation_preserves_membership_and_retired_holding_prices():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    try:
        pools = AssetPoolService(engine)
        channel = PRODUCTION_LANES["us_stock_sp500"].research_source_channel
        current = pools.resolve(profile="research_backtest", activation_channel=channel)
        # A same-date reference rebind retains the membership proof through an
        # explicit immutable predecessor, rather than copying its disclosure.
        proof = current
        seen = set()
        while True:
            assert proof.asset_pool_revision_id not in seen
            seen.add(proof.asset_pool_revision_id)
            with engine.connect() as c:
                disclosure = c.scalar(
                    text(
                        "SELECT disclosure_document FROM data.quality_gate_assessment WHERE quality_gate_id=:id"
                    ),
                    dict(id=proof.quality_gate_id),
                )
            if disclosure.get("membership_policy"):
                break
            assert "shared_reference_rebindings" in disclosure
            parent = pools.resolve(
                profile="research_backtest",
                activation_channel=channel,
                asset_pool_revision_id=UUID(disclosure["predecessor_pool"]),
            )
            assert parent.membership_revision_id == proof.membership_revision_id
            assert (parent.coverage_start, parent.coverage_end) == (
                proof.coverage_start,
                proof.coverage_end,
            )
            assert parent.lifecycle_events == proof.lifecycle_events
            proof = parent
        assert disclosure.get("membership_policy") in {
            "consecutive_observed_members_unchanged",
            "reviewed_dated_membership_replay_v1",
        }, "required automatic historical continuation has not been published"
        prior = pools.resolve(
            profile="research_backtest",
            activation_channel=channel,
            asset_pool_revision_id=UUID(disclosure["prior_release"]),
        )
        assert current.coverage_end > prior.coverage_end
        from style_rotation.data.membership_history import pin_membership

        before = pin_membership(
            engine, prior.universe_definition_id, revision_id=prior.membership_revision_id
        )
        after = pin_membership(
            engine, current.universe_definition_id, revision_id=current.membership_revision_id
        )
        assert after.timeline(
            start=prior.coverage_start, end=prior.coverage_end
        ) == before.timeline(start=prior.coverage_start, end=prior.coverage_end)
        assert current.lifecycle_events == prior.lifecycle_events
        assert disclosure["provider_pit_claim"] is False
        retained = [
            state
            for state in current.asset_states
            if "historical_member_exit_holding_only" in state.reason_codes
            and state.effective_to > current.coverage_end
            and state.has_usable_market_data
        ]
        assert retained
        for state in retained:
            index = ExecutionConstraintIndex(
                {str(state.security_sid): (state,)}, {}, {}, None, None
            )
            assert not can_enter(index, str(state.security_sid), current.coverage_end)
            assert can_exit(index, str(state.security_sid), current.coverage_end)
        # Current execution reads canonical asset heads, not the compatibility
        # release's historical market binding. Verify actual retained holdings.
        from style_rotation.data.security_history import pin_security_history, read_security_history
        from style_rotation.data.unified import UnifiedAssetData

        assets = UnifiedAssetData(
            engine, Path(cfg["output_root"]) / "asset-data", historical_assembly=True
        )
        for state in retained:
            ref = pin_security_history(
                assets,
                state.security_sid,
                as_of=current.coverage_end,
                known_at=current.knowledge_cutoff_at,
            )
            frame = read_security_history(assets, ref)
            final = frame.loc[frame.session_date.dt.date == current.coverage_end]
            assert len(final) == 1 and final.close_as_traded.gt(0).all()
            assert str(final.trading_listing_sid.iloc[0]) == str(state.listing_sid)
        from style_rotation.data.ingestion.research import publish_research_tail

        before_id = current.asset_pool_revision_id
        publish_research_tail(engine, Path(cfg["output_root"]), "us_stock_sp500")
        assert (
            pools.resolve(
                profile="research_backtest", activation_channel=channel
            ).asset_pool_revision_id
            == before_id
        )
    finally:
        engine.dispose()
