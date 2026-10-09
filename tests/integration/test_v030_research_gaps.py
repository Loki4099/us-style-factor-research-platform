import json
import os
import uuid
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.ingestion.gaps import assert_research_gap_free, research_gaps

pytestmark = pytest.mark.integration


def test_gap_gate_scopes_dates_universe_and_resolution():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    engine = create_engine(
        json.loads(Path("deployment/v030-runtime.json").read_bytes())["database_url"]
    )
    assert engine.url.database == "style_rotation_v030_candidate"
    with engine.connect() as c:
        transaction = c.begin()
        try:
            universe = uuid.UUID("25a42f6f-758e-5a23-aacc-58bb4a2bbb87")
            rows = research_gaps(c, universe)
            assert {r["symbol"]: r["missing_sessions"] for r in rows} == {
                "EA": 24,
                "AVB": 33,
                "EQR": 62,
            }
            with pytest.raises(ValueError, match="research_unresolved_member_price_gaps:119"):
                assert_research_gap_free(c, universe, date(2026, 7, 1), date(2026, 9, 29))
            assert_research_gap_free(c, uuid.uuid4(), date(2026, 7, 1), date(2026, 9, 29))
            assert_research_gap_free(c, universe, date(2026, 9, 29), date(2026, 9, 29))
            before = c.scalar(text("SELECT count(*) FROM ops.collection_gap"))
            c.execute(
                text(
                    "INSERT INTO ops.collection_gap SELECT * FROM ops.collection_gap "
                    "ON CONFLICT DO NOTHING"
                )
            )
            assert c.scalar(text("SELECT count(*) FROM ops.collection_gap")) == before
            c.execute(
                text(
                    "UPDATE ops.collection_gap SET status='not_applicable' "
                    "WHERE reason_code='provider_no_price_rows'"
                )
            )
            assert_research_gap_free(c, universe, date(2026, 7, 1), date(2026, 9, 29))
        finally:
            transaction.rollback()
    engine.dispose()


def test_actual_release_scope_ignores_nonadmitted_member_but_keeps_held_gap():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    from style_rotation.data.asset_pool import AssetPoolService
    from style_rotation.data.ingestion.gaps import assess_release_gaps
    from style_rotation.data.production import PRODUCTION_LANES

    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    plan = json.loads(Path("reports/v0.30/p1/historical-state-plan-20260930.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    try:
        original = AssetPoolService(engine).resolve(
            profile="research_backtest",
            activation_channel=PRODUCTION_LANES["us_stock_sp500"].research_source_channel,
            asset_pool_revision_id=uuid.UUID(plan["prior_release"]),
        )
        with engine.connect() as c:
            assessment = assess_release_gaps(
                c,
                original.universe_definition_id,
                original.coverage_start,
                date.fromisoformat(plan["target"]),
                original.asset_states,
            )
        assert len(assessment["blocked"]) == 95
        assert len(assessment["outside_release_scope"]) == 24
    finally:
        engine.dispose()


def test_real_gap_ledger_can_be_discharged_by_disclosed_states_without_resolving_source():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from style_rotation.data.baseline import ResearchAssetStateRow
    from style_rotation.data.ingestion.quarantine import (
        ResearchQuarantine,
        publish_quarantined_research_pool,
    )

    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    universe = uuid.UUID("25a42f6f-758e-5a23-aacc-58bb4a2bbb87")
    now = datetime.now(UTC)
    with engine.connect() as c:
        before = c.scalar(text("SELECT count(*) FROM ops.collection_gap WHERE status='blocked'"))
        records = list(
            c.execute(
                text("""SELECT DISTINCT l.security_sid,l.listing_sid
            FROM catalog.listing l WHERE l.security_sid IN
            ('deb0f0cb-643b-5f76-bb95-00dc7845cdc2','e9d6af5d-8c33-5697-9d9c-57ed828c87ac')""")
            ).mappings()
        )
    # Final publisher is intercepted: exercise actual DB gate, never publish
    # a test membership history or alter the active research head.
    repository = SimpleNamespace(
        _engine=engine, publish_research_asset_pool=lambda **kwargs: kwargs
    )
    states = tuple(
        ResearchAssetStateRow(
            r["security_sid"], r["listing_sid"], date(2026, 7, 1), date(2026, 9, 29)
        )
        for r in records
    )
    decisions = tuple(
        ResearchQuarantine(r["security_sid"], date(2026, 7, 1), now, ("integration-fixture-only",))
        for r in records
    )
    result = publish_quarantined_research_pool(
        repository,
        decisions=decisions,
        asset_states=states,
        universe_definition_id=universe,
        coverage_start=date(2026, 7, 1),
        coverage_end=date(2026, 9, 28),
        knowledge_cutoff_at=now,
        disclosure_document={},
    )
    assessment = result["disclosure_document"]["source_gap_assessment"]
    assert len(assessment["quarantined"]) == 95
    assert len(assessment["outside_release_scope"]) == 24
    assert not assessment["blocked"]
    with engine.connect() as c:
        assert (
            c.scalar(text("SELECT count(*) FROM ops.collection_gap WHERE status='blocked'"))
            == before
        )
    engine.dispose()
