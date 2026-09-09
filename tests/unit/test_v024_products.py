from __future__ import annotations

import json
from pathlib import Path

import pytest

from style_rotation.catalog.products import load_product_registry

ROOT = Path(__file__).resolve().parents[2]
PRODUCTS = ROOT / "v0.24" / "registries" / "products.v0.24.0.json"
DATA_CONTRACTS = ROOT / "v0.24" / "catalogs" / "data_contracts.v0.24.0.json"
ASSETS = ROOT / "v0.24" / "registries" / "assets.v0.24.0.json"
FACTORS = ROOT / "v0.24" / "registries" / "factors.v0.24.0.json"
METHODS = ROOT / "v0.24" / "registries" / "research_methods.v0.24.0.json"


def test_v024_product_contract_is_advisory_and_dependency_closed() -> None:
    registry = load_product_registry(PRODUCTS)

    assert registry.contract_kind == "products"
    assert registry.contract_version == "0.24.0"
    assert registry.scope.service_mode == "advisory_target_allocation_only"
    assert registry.scope.broker_connectivity == "unsupported"
    assert registry.deployment.usage_profile == "production_current"
    assert registry.deployment.lifecycle_states == ("active", "suspended")
    assert registry.identity.active_version_rule == ("at_most_one_active_version_per_product")
    assert not (PRODUCTS.parent / "products.json").exists()


def test_product_promotion_copies_evidence_and_preserves_reconstruction_warnings() -> None:
    registry = load_product_registry(PRODUCTS)

    assert registry.promotion.source == (
        "completed_ephemeral_experiment_result_with_no_failed_branches"
    )
    assert registry.promotion.branch_cohort == (
        "exactly_one_decision_schedule_with_both_required_cost_profiles"
    )
    assert registry.promotion.evidence_transfer == (
        "copy_and_verify_never_retain_a_required_experiment_fk"
    )
    assert registry.promotion.experiment_after_success == (
        "may_expire_without_affecting_the_product"
    )
    assert set(registry.promotion.recognized_reconstruction_warning_codes) == {
        "historical_membership_retrospective",
        "retrospective_price_snapshot",
    }
    assert registry.promotion.quality_warning_permission == (
        "warnings_are_copied_and_displayed_but_never_block_product_creation"
    )
    assert not (ROOT / "frontend/src/pages/CurrentProductsPage.tsx").exists()
    api_client = (ROOT / "frontend/src/api/client.ts").read_text(encoding="utf-8")
    product_page = (ROOT / "frontend/src/pages/ProductsPage.tsx").read_text(
        encoding="utf-8"
    )
    assert "/api/v2/current/products" in api_client
    assert "api.runProduct" in product_page
    assert "current_recommendation" in product_page
    assert "backtests" in product_page


def test_product_supervised_models_retrain_only_on_due_decisions() -> None:
    registry = load_product_registry(PRODUCTS)

    assert registry.model_refresh.supervised_refresh == (
        "retrain_only_when_the_bound_weekly_or_monthly_decision_is_due"
    )
    assert registry.model_refresh.training_batch_retention == (
        "ephemeral_until_the_atomic_recommendation_attempt_finishes"
    )
    assert registry.model_refresh.training_failure == (
        "publish_no_state_and_no_recommendation_and_do_not_silently_reuse_a_prior_model"
    )
    assert registry.failure_policy.stale_model_fallback == "forbidden"


def test_product_retirement_is_verified_physical_purge() -> None:
    registry = load_product_registry(PRODUCTS)

    assert registry.deployment.retirement_command == (
        "retired_means_verified_physical_purge_not_a_persisted_lifecycle_state"
    )
    assert registry.retention.retirement_recovery == ("none_recreation_requires_a_new_promotion")
    assert "retired" not in registry.deployment.lifecycle_states


def test_product_owns_exact_runtime_identities_without_dangling_asset_names() -> None:
    registry = load_product_registry(PRODUCTS)

    assert "research_asset_pool_revision_id" in registry.identity.semantic_identity_fields
    assert "research_asset_selection_identity" in registry.identity.semantic_identity_fields
    assert "market_execution_environment_key" in registry.identity.semantic_identity_fields
    assert "benchmark_policy_key" in registry.identity.semantic_identity_fields
    assert "production_activation_channel" in registry.identity.semantic_identity_fields
    assert "production_asset_selection_identity" in registry.identity.semantic_identity_fields
    assert "asset_pool_definition_id" not in registry.identity.semantic_identity_fields
    assert "frequency" not in registry.runtime_identity_policy.model_state_identity_fields
    assert "schedule_id" in registry.runtime_identity_policy.recommendation_identity_fields


def test_product_benchmark_and_production_scope_follow_the_source_environment() -> None:
    registry = load_product_registry(PRODUCTS)

    assert registry.research_evidence.benchmark_source == (
        "source_market_execution_environment"
    )
    assert set(registry.research_evidence.benchmark_identity_fields) == {
        "market_execution_environment_key",
        "benchmark_policy_key",
        "benchmark_subject_security_key",
        "benchmark_dataset_revision_id",
    }
    assert registry.deployment.production_binding == (
        "exact_activation_channel_and_all_pool_or_security_sid_subset_are_frozen_per_product_version"
    )
    assert registry.deployment.asset_selection_mapping == (
        "research_all_pool_maps_to_bound_production_channel_current_membership_and_research_subset_maps_to_the_exact_security_sid_subset"
    )


def test_product_quality_warnings_are_disclosure_not_permissions() -> None:
    registry = load_product_registry(PRODUCTS)

    assert registry.deployment.activation_permission == (
        "user_controlled_and_never_blocked_by_quality_warnings"
    )
    assert registry.recommendation.quality_warning_permission == (
        "warnings_are_visible_and_never_block_creation_activation_or_a_run_attempt"
    )
    assert registry.deployment.input_unavailability == (
        "attempt_the_due_run_and_publish_no_new_recommendation_when_required_inputs_are_objectively_unavailable"
    )


def test_product_datasets_close_research_and_production_persistence() -> None:
    data = json.loads(DATA_CONTRACTS.read_text(encoding="utf-8"))
    datasets = {item["key"]: item for item in data["datasets"]}

    assert set(datasets["signal_value_daily"]["allowed_usage_profiles"]) == {
        "research_backtest",
        "production_current",
    }
    assert set(datasets["decision_schedule"]["allowed_usage_profiles"]) == {
        "research_backtest",
        "production_current",
    }
    assert datasets["product_research_evidence_daily"]["allowed_usage_profiles"] == [
        "research_backtest"
    ]
    assert datasets["product_model_state"]["allowed_usage_profiles"] == ["production_current"]
    assert datasets["product_recommendation_snapshot"]["allowed_usage_profiles"] == [
        "production_current"
    ]
    recommendation_fields = {
        item["name"] for item in datasets["product_recommendation_snapshot"]["fields"]
    }
    assert "share_quantity" not in recommendation_fields
    assert "actual_position" not in recommendation_fields
    assert {"decision_cutoff_at", "data_known_at", "effective_session"} <= (recommendation_fields)


def test_product_dependency_closure_rejects_missing_governed_field(tmp_path: Path) -> None:
    products = json.loads(PRODUCTS.read_text(encoding="utf-8"))
    products["recommendation"]["dataset"]["required_fields"].append("missing_field")
    candidate = tmp_path / "products.v0.24.0.json"
    candidate.write_text(json.dumps(products), encoding="utf-8")

    with pytest.raises(ValueError, match="omits fields"):
        load_product_registry(
            candidate,
            data_contracts_path=DATA_CONTRACTS,
            assets_path=ASSETS,
            factors_path=FACTORS,
            research_methods_path=METHODS,
        )


def test_product_dependency_closure_rejects_an_environment_without_benchmark(
    tmp_path: Path,
) -> None:
    methods = json.loads(METHODS.read_text(encoding="utf-8"))
    methods["market_execution_environments"][0]["benchmark_policy_key"] = ""
    candidate = tmp_path / "research_methods.v0.24.0.json"
    candidate.write_text(json.dumps(methods), encoding="utf-8")

    with pytest.raises(ValueError, match="benchmark identity"):
        load_product_registry(
            PRODUCTS,
            data_contracts_path=DATA_CONTRACTS,
            assets_path=ASSETS,
            factors_path=FACTORS,
            research_methods_path=candidate,
        )


def test_product_contract_contains_no_legacy_identity_or_inventory_constants() -> None:
    raw = PRODUCTS.read_text(encoding="utf-8")

    for retired in (
        "v021",
        "v022",
        "v023",
        "product_enrollment_id",
        "execution_version_id",
        "qualification_version_id",
        "112",
    ):
        assert retired not in raw
