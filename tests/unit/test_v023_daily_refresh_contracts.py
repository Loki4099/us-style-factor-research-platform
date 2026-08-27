from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from style_rotation.v023.daily_refresh_contracts import (
    DailyRefreshAvailabilityPolicy,
    RefreshCycleIdentity,
    RefreshGenerationIdentity,
    load_daily_refresh_policy,
)


def test_frozen_daily_refresh_policy_loads_with_exact_known_at_rules() -> None:
    policy = load_daily_refresh_policy()

    assert policy.safe_delay_after_close_minutes == 150
    assert policy.retry_deadline_local == "08:30"
    assert policy.max_assets_per_partition_bucket == 32
    by_key = {item.input_key: item for item in policy.availability}
    assert by_key["VIX.close_raw"].staleness_xnys_sessions == 0
    assert by_key["FRED.DGS10"].publication_lag_xnys_sessions == 1
    assert by_key["FRED.DGS10"].staleness_xnys_sessions == 5
    assert by_key["SP500.membership"].staleness_calendar_days == 8
    assert len(policy.fingerprint) == 64


def test_refresh_generation_distinguishes_late_correction_from_original_run() -> None:
    cycle = RefreshCycleIdentity(
        dataset_key="us_etf_daily_market_exact20",
        target_session=date(2026, 8, 26),
        refresh_scope_fingerprint="1" * 64,
        provider_contract_fingerprint="2" * 64,
        cleaning_version_fingerprint="3" * 64,
        calendar_version_fingerprint="4" * 64,
    )
    original = RefreshGenerationIdentity(
        cycle=cycle,
        refresh_mode="normal",
        generation_ordinal=1,
    )
    correction = RefreshGenerationIdentity(
        cycle=cycle,
        refresh_mode="late_revision",
        parent_revision_fingerprint="5" * 64,
        generation_ordinal=2,
    )

    assert original.fingerprint != correction.fingerprint
    assert original.cycle.fingerprint == correction.cycle.fingerprint


def test_refresh_policy_rejects_duplicate_series_keys() -> None:
    document = load_daily_refresh_policy().model_dump(mode="json")
    document["availability"].append(document["availability"][0])

    with pytest.raises(ValidationError, match="availability keys must be unique"):
        DailyRefreshAvailabilityPolicy.model_validate(document)


def test_reconciliation_generation_requires_request_key() -> None:
    cycle = RefreshCycleIdentity(
        dataset_key="us_sp500_historical_daily_free_research_v1",
        target_session=date(2026, 8, 26),
        refresh_scope_fingerprint="1" * 64,
        provider_contract_fingerprint="2" * 64,
        cleaning_version_fingerprint="3" * 64,
        calendar_version_fingerprint="4" * 64,
    )
    with pytest.raises(ValidationError, match="requires a request key"):
        RefreshGenerationIdentity(
            cycle=cycle,
            refresh_mode="reconciliation",
            generation_ordinal=1,
        )

