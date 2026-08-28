from __future__ import annotations

import os
from datetime import date

import pytest
from sqlalchemy import text

from style_rotation.data.refresh.contracts import load_daily_refresh_policy
from style_rotation.data.refresh.planning import (
    RefreshScopeSnapshot,
    RefreshStage,
    RefreshSubject,
    plan_incremental_refresh,
)
from style_rotation.data.refresh.repository import DailyRefreshRepository
from style_rotation.data.refresh.reserve import DailyReserveRefreshService
from style_rotation.persistence.database import reset_database
from style_rotation.persistence.session import create_postgres_engine

pytestmark = pytest.mark.integration
DATABASE_URL = os.getenv("STYLE_ROTATION_TEST_DATABASE_URL")


@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_daily_reserve_calendar_sequence_matches_current_postgres_schema() -> None:
    assert DATABASE_URL is not None
    reset_database(DATABASE_URL, "style_rotation_test", "test")
    engine = create_postgres_engine(DATABASE_URL)

    assert DailyReserveRefreshService(engine)._next_calendar_version("XNYS") == 1


@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_daily_refresh_repository_persists_stage_and_first_root_cause() -> None:
    assert DATABASE_URL is not None
    reset_database(DATABASE_URL, "style_rotation_test", "test")
    engine = create_postgres_engine(DATABASE_URL)
    policy = load_daily_refresh_policy()
    scope = RefreshScopeSnapshot(
        dataset_key="us_etf_daily_market_exact20",
        asset_domain="etf",
        subjects=(
            RefreshSubject(
                subject_key="security.spy",
                subject_type="security",
                provider_key="yahoo_chart",
                provider_symbol="SPY",
                cold_start=date(2004, 12, 31),
                required_history_sessions=504,
            ),
        ),
        availability_policy_fingerprint=policy.fingerprint,
        provider_contract_fingerprint="1" * 64,
        cleaning_version_fingerprint="2" * 64,
        calendar_version_fingerprint="3" * 64,
    )
    plan = plan_incremental_refresh(
        scope,
        target_session=date(2026, 8, 25),
        watermarks={"security.spy": date(2026, 8, 24)},
        policy=policy,
    )
    repository = DailyRefreshRepository(engine)
    scope_publication = repository.publish_scope(scope)
    run = repository.plan_run(
        plan, scope_id=scope_publication.refresh_scope_snapshot_id
    )
    assert run.status is RefreshStage.PLANNED

    claimed = repository.claim(run.run_id, worker_key="refresh-integration")
    assert claimed.lease_owner == "refresh-integration"
    acquiring = repository.transition(
        run.run_id,
        worker_key="refresh-integration",
        target=RefreshStage.ACQUIRING,
        details={"provider": "yahoo_chart"},
    )
    assert acquiring.status is RefreshStage.ACQUIRING

    failed = repository.fail(
        run.run_id,
        worker_key="refresh-integration",
        error_code="provider_unavailable",
        message="preserve this first root cause",
    )
    assert failed.status is RefreshStage.FAILED
    assert failed.lease_owner is None
    assert failed.first_root_cause_code == "provider_unavailable"

    with engine.connect() as connection:
        events = tuple(
            connection.execute(
                text(
                    "SELECT sequence_number,stage,event_type FROM "
                    "ops.v023_data_refresh_event WHERE data_refresh_run_id=:run "
                    "ORDER BY sequence_number"
                ),
                {"run": run.run_id},
            ).mappings()
        )
    assert events == (
        {
            "sequence_number": 1,
            "stage": "acquiring",
            "event_type": "stage_transition",
        },
        {
            "sequence_number": 2,
            "stage": "failed",
            "event_type": "first_root_cause",
        },
    )
