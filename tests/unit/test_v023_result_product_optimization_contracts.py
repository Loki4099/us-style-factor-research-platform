from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from style_rotation.config.result_product_optimization import (
    load_product_recommendation_policy,
    load_result_interval_policy,
)
from style_rotation.data.refresh.contracts import DailyRefreshAvailabilityPolicy

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = (
    ROOT
    / "v0.23"
    / "evidence"
    / "result_product_optimization_wp0_golden.20260828.json"
)


def test_wp0_interval_contract_freezes_public_full_10y_4y_1y_windows() -> None:
    policy = load_result_interval_policy()

    assert policy.status == "wp0_frozen"
    assert policy.methodology_key == "current-result-interval-carry-in-v1"
    assert tuple(window.window_key for window in policy.windows) == (
        "full_history",
        "trailing_10_years",
        "trailing_4_years",
        "trailing_1_year",
    )
    assert tuple(window.trailing_calendar_years for window in policy.windows) == (
        None,
        10,
        4,
        1,
    )
    assert policy.read_path_mutation_policy == "forbidden"
    assert policy.series_operation_order == "slice_then_downsample"
    assert len(policy.fingerprint) == 64


def test_wp0_recommendation_contract_preserves_lkg_and_separates_pricing() -> None:
    policy = load_product_recommendation_policy()

    assert policy.status == "wp0_frozen"
    assert policy.current_head_projection == (
        "latest_valid_append_only_activation_event"
    )
    assert "missing" in policy.successor_failure_states_that_preserve_last_known_good
    assert policy.lifecycle.suspended == (
        "last_known_good_visible_non_executable_successor_disabled"
    )
    assert policy.pricing.target_weight_visibility_when_stale == "visible"
    assert policy.pricing.reference_shares_when_stale == "unavailable"
    assert policy.ranking.etf_full_count == 20
    assert policy.ranking.stock_default_page_size == 50
    assert policy.worker.standard_startup_default is True
    assert policy.worker.failure_scope == "product_capability_degraded_only"
    assert len(policy.fingerprint) == 64


def test_wp0_recommendation_grace_must_match_versioned_daily_refresh_policy() -> None:
    baseline = load_product_recommendation_policy()
    mismatched = DailyRefreshAvailabilityPolicy.model_validate(
        {
            **json.loads(
                (
                    ROOT
                    / "v0.23"
                    / "policies"
                    / "daily_refresh_availability.v0.23.0.json"
                ).read_text(encoding="utf-8")
            ),
            "retry_deadline_local": "09:00",
            "decision_grace_deadline_local": "09:00",
        }
    )

    with pytest.raises(ValueError, match="grace deadlines differ"):
        baseline.validate_daily_refresh_grace(mismatched)


def test_wp0_real_result_and_product_state_golden_are_frozen() -> None:
    document = json.loads(GOLDEN.read_text(encoding="utf-8"))

    assert document["status"] == "wp0_frozen"
    assert document["policy_fingerprints"] == {
        "result_interval_diagnostics": load_result_interval_policy().fingerprint,
        "product_recommendation_continuity": (
            load_product_recommendation_policy().fingerprint
        ),
        "daily_refresh_availability": (
            "4b3c45192624c5274da1d36a020488d24d3a3d095244cac50615c3314bdc6dc4"
        ),
    }
    assert document["real_result"] == {
        "result_evidence_snapshot_id": "d8b5c1e0-aea9-5520-ad66-eefd57744363",
        "result_artifact_id": "4ec2b0b4-41dd-4b04-ba1e-15843a3fb120",
        "cohort_key": "us_etf_exact20_weekly",
        "frequency": "weekly",
        "effective_start": "2007-01-03",
        "effective_end": "2026-08-25",
        "observed_display_metrics_only": {
            "strategy_cagr": "0.0936",
            "benchmark_cagr": "0.1095",
            "cagr_spread": "-0.0159",
            "sharpe_ratio": "0.62",
            "maximum_drawdown": "-0.2085",
        },
        "observed_display_metrics_are_rounded": True,
        "strict_parity_source": "database_metric_document_when_available",
    }
    windows = {item["window_key"]: item for item in document["resolved_window_fixture"]}
    assert date.fromisoformat(windows["trailing_10_years"]["requested_start"]) == date(
        2016, 8, 25
    )
    assert date.fromisoformat(windows["trailing_4_years"]["requested_start"]) == date(
        2022, 8, 25
    )
    assert date.fromisoformat(windows["trailing_1_year"]["requested_start"]) == date(
        2025, 8, 25
    )
    fixtures = {item["fixture_key"]: item for item in document["product_state_fixtures"]}
    assert fixtures["completed_previous_successor_pending"][
        "expected_last_known_good_visible"
    ]
    assert fixtures["completed_previous_successor_missing"][
        "expected_recommendation_state"
    ] == "carried_forward_degraded"
    assert fixtures["new_exact20_product_bootstrap"]["expected_not_oos"] is True
    assert fixtures["new_stock_product_membership_blocked"][
        "expected_recommendation_state"
    ] == "unavailable"
