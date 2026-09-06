from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "reports" / "v0.24" / "wp6-api-frontend-baseline.v0.24.json"
CASES = (
    ROOT / "tests" / "fixtures" / "v024" / "wp6_api_frontend_acceptance_cases.v0.24.json"
)

EXPECTED_CASE_OWNERS = {
    "route_round_trip_restores_same_running_task": "WP6.2",
    "browser_refresh_restores_same_running_task": "WP6.2",
    "new_submission_never_silently_orphans_prior_task": "WP6.2",
    "stale_task_removal_preserves_other_session_tasks": "WP6.2",
    "workspace_epoch_invalidates_incompatible_client_state": "WP6.2",
    "legal_window_is_explicitly_selected_before_submit": "WP6.3",
    "upstream_change_reconciles_downstream_selection": "WP6.3",
    "factor_catalog_pagination_reaches_every_definition": "WP6.4",
    "maintenance_mode_allows_cancel_and_release_only": "WP6.2",
    "incomplete_task_keeps_successful_results_and_failures": "WP6.5",
    "result_decimation_preserves_endpoints_and_risk_extrema": "WP6.5",
    "public_api_errors_are_stable_sanitized_and_correlated": "WP6.1",
    "openapi_is_only_frontend_contract_source": "WP6.1",
    "unchanged_task_poll_avoids_full_history_transfer": "WP6.2",
    "static_shell_and_favicon_never_return_server_error": "WP6.1",
    "product_runtime_remains_explicitly_fail_closed": "WP6.1",
}

EXPECTED_DEFECT_OWNERS = {
    "experiment_progress_loses_canonical_owner": "WP6.2",
    "experiment_launch_skips_window_confirmation": "WP6.3",
    "frontend_and_openapi_contracts_drift": "WP6.1",
    "task_poll_retransfers_full_history": "WP6.2",
    "catalog_flow_is_capped_and_overfetches": "WP6.4",
    "result_path_can_hide_risk_extrema": "WP6.5",
    "error_contract_is_unstable_and_uncorrelated": "WP6.1",
    "maintenance_blocks_task_cleanup": "WP6.2",
    "static_favicon_route_returns_server_error": "WP6.1",
    "frontend_has_no_mounted_flow_coverage": "WP6.6",
    "frontend_contains_retired_ui_assets_and_copy": "WP6.7",
}


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_wp6_acceptance_cases_are_frozen_and_owned() -> None:
    fixture = _load(CASES)
    owners = {item["case_key"]: item["owner"] for item in fixture["cases"]}

    assert fixture["schema"] == "migratory_bird.wp6_api_frontend_acceptance_cases.v0.24"
    assert fixture["release_key"] == "MigratoryBird-v0.24"
    assert owners == EXPECTED_CASE_OWNERS
    assert all(item["invariant"] for item in fixture["cases"])
    assert all(item["current_failure_evidence"] for item in fixture["cases"])
    assert all(item["required_evidence"] for item in fixture["cases"])


def test_wp6_baseline_binds_exact_source_build_and_acceptance_evidence() -> None:
    baseline = _load(BASELINE)

    assert baseline["schema"] == "migratory_bird.wp6_api_frontend_baseline.v0.24"
    assert baseline["release_key"] == "MigratoryBird-v0.24"
    assert baseline["work_package"] == "WP6.0"
    assert baseline["status"] == "frozen"
    assert baseline["measurement_status"] == "observed_not_inferred"
    assert baseline["source"]["acceptance_cases_sha256"] == _sha256(CASES)

    source = baseline["source"]["source_snapshot"]
    assert source["file_count"] >= 20
    assert source["byte_count"] > 0
    assert len(source["aggregate_sha256"]) == 64
    assert all(len(item["sha256"]) == 64 for item in source["files"])

    build = baseline["frontend"]["production_build"]
    assert build["build_directory_exists"] is True
    assert build["artifact_count"] >= 3
    assert any(str(item["path"]).endswith(".js") for item in build["artifacts"])
    assert any(str(item["path"]).endswith(".css") for item in build["artifacts"])


def test_wp6_api_and_frontend_defects_are_observed_not_hidden() -> None:
    baseline = _load(BASELINE)
    api = baseline["api"]
    openapi = api["openapi"]
    responses = {
        item["endpoint"]: item for item in api["observed_get_responses"]
    }
    frontend = baseline["frontend"]
    debt = frontend["debt"]

    assert openapi["path_count"] >= 20
    assert openapi["operation_count"] >= openapi["path_count"]
    assert openapi["schema_count"] >= 20
    assert openapi["runtime_matches_generated_json"] is True
    assert openapi["canonical_sha256"] == openapi["generated_json_canonical_sha256"]
    assert openapi["research_methods_schema_is_untyped_map"] is True
    assert responses["/api/v2/health"]["status_code"] == 200
    assert responses["/api/v2/current/research-methods"]["byte_count"] > 10_000
    factor_endpoint = "/api/v2/current/factor-library?asset_type=stock&scope=asset&limit=200"
    assert responses[factor_endpoint]["byte_count"] > 100_000
    assert responses["/favicon.ico"]["status_code"] == 500

    assert frontend["source_tests"]["test_case_count"] == 6
    assert frontend["source_tests"]["mounted_component_test_file_count"] == 0
    assert debt["single_scalar_current_task_storage"] is True
    assert debt["hard_coded_factor_page_limit_200"] is True
    assert debt["one_second_full_task_poll"] is True
    assert len(debt["manual_research_contract_interfaces"]) == 6
    assert len(debt["stale_css_markers_present"]) == 7


def test_wp6_defect_closure_and_regression_policy_are_frozen() -> None:
    baseline = _load(BASELINE)
    owners = {
        item["defect_key"]: item["must_be_closed_by"]
        for item in baseline["baseline_defects"]
    }
    policy = baseline["acceptance_policy"]

    assert owners == EXPECTED_DEFECT_OWNERS
    assert policy["correctness_cases"] == (
        "mandatory_no_waiver_for_visual_or_performance_improvement"
    )
    assert policy["case_inventory_rule"] == (
        "append_only_until_wp6_7_every_case_bound_to_executable_evidence"
    )
    assert policy["contract_rule"] == (
        "openapi_generated_types_are_the_only_frontend_server_contract_source"
    )
    assert policy["performance_comparison"]["bundle_regression_limit_fraction"] == 0.10
    assert policy["product_boundary"].startswith("Product operations stay explicit")
