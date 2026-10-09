from __future__ import annotations

import json
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from style_rotation.config.runtime_release import runtime_contract_release


class RotationParentCandidateSeed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    pool_key: str = Field(min_length=1)
    security_allowlist: tuple[str, ...] = Field(min_length=1)
    asset_selection_mode: Literal["all_pool", "subset"] = "subset"
    frequency: Literal["weekly", "monthly"]
    model_family_key: str = Field(min_length=1)
    factor_definition_ids: tuple[str, ...] = Field(min_length=1)
    factor_transform: Literal["cs_rank_centered", "raw"]
    training_preset_key: str | None
    target_key: str | None
    top_k: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_parent(self) -> RotationParentCandidateSeed:
        if len(set(self.security_allowlist)) != len(self.security_allowlist):
            raise ValueError("Candidate allowlist contains duplicate Securities")
        if len(set(self.factor_definition_ids)) != len(self.factor_definition_ids):
            raise ValueError("Candidate factor list contains duplicates")
        if self.top_k > len(self.security_allowlist):
            raise ValueError("Candidate top K exceeds its fixed universe")
        if (self.training_preset_key is None) != (self.target_key is None):
            raise ValueError("Candidate training preset and target must be bound together")
        return self


class RotationTimingCandidateSeed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    method_key: str = Field(min_length=1)
    factor_definition_id: str = Field(min_length=1)
    anchor_security: str = Field(min_length=1)


class RotationProductCandidateSeed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    product_key: str = Field(pattern=r"^[A-Z][A-Z0-9_]+$")
    source_strategy_key: str = Field(min_length=1)
    research_cutoff: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    deployment_grade: Literal["P1_ACCEPTANCE_CANDIDATE", "P2_SHADOW", "RESEARCH_ONLY"]
    parent: RotationParentCandidateSeed
    timing: RotationTimingCandidateSeed | None
    cost_bps_per_side: tuple[Literal[10, 20], ...]
    adaptive_direction: Literal[False]
    activation_policy: Literal["replay_then_explicit_product_promotion"]

    @model_validator(mode="after")
    def validate_costs(self) -> RotationProductCandidateSeed:
        if self.cost_bps_per_side != (10, 20):
            raise ValueError("Candidate must retain both frozen cost profiles")
        return self


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DatasetContractRef(StrictModel):
    dataset_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    usage_profile: Literal["research_backtest", "production_current"]
    required_fields: tuple[str, ...] = Field(min_length=1)


class ProductScopeSeed(StrictModel):
    service_mode: Literal["advisory_target_allocation_only"]
    broker_connectivity: Literal["unsupported"]
    persisted_output: Literal["recommended_target_allocation_not_actual_account_position"]
    forbidden_capabilities: tuple[str, ...]
    current_analysis_scope: Literal[
        "derived_only_from_the_same_passed_production_inputs_and_published_recommendation"
    ]

    @model_validator(mode="after")
    def validate_scope(self) -> ProductScopeSeed:
        if set(self.forbidden_capabilities) != {
            "broker_order_submission",
            "fill_or_execution_accounting",
            "actual_account_position_persistence",
            "trade_quantity_recommendation",
        }:
            raise ValueError("Product forbidden capabilities are incomplete")
        return self


class ProductIdentitySeed(StrictModel):
    definition_identity: Literal["stable_product_key"]
    version_identity: Literal["immutable_semantic_product_version_fingerprint"]
    display_metadata_identity: Literal[
        "name_and_description_are_mutable_and_excluded_from_semantic_fingerprint"
    ]
    version_mutation: Literal["forbidden_new_semantics_require_a_new_version"]
    active_version_rule: Literal["at_most_one_active_version_per_product"]
    semantic_identity_fields: tuple[str, ...]

    @model_validator(mode="after")
    def validate_identity(self) -> ProductIdentitySeed:
        required = {
            "stable_product_key",
            "contract_release_sha256",
            "product_research_evidence_fingerprint",
            "research_asset_pool_revision_id",
            "factor_definition_ids",
            "signal_transformation_fingerprints",
            "model_family_and_preset_keys",
            "strategy_and_defense_preset_keys",
            "decision_schedule_key",
            "backtest_policy_key",
            "market_execution_environment_key",
            "benchmark_policy_key",
            "research_asset_selection_identity",
            "production_usage_profile_key",
            "production_activation_channel",
            "production_asset_selection_identity",
        }
        if set(self.semantic_identity_fields) != required:
            raise ValueError("Product Version semantic identity fields are incomplete")
        return self


class ProductPromotionSeed(StrictModel):
    source: Literal["completed_ephemeral_experiment_result_with_no_failed_branches"]
    user_confirmation: Literal["required"]
    transaction: Literal["atomically_create_product_version_and_product_owned_research_evidence"]
    evidence_transfer: Literal["copy_and_verify_never_retain_a_required_experiment_fk"]
    experiment_after_success: Literal["may_expire_without_affecting_the_product"]
    branch_cohort: Literal[
        "exactly_one_decision_schedule_with_both_required_cost_profiles",
        "exactly_one_framework_frequency_pair_with_both_required_cost_profiles",
    ]
    membership_admission: Literal[
        "source_experiment_membership_evidence_and_warnings_are_preserved_without_product_requalification"
    ]
    quality_warning_permission: Literal[
        "warnings_are_copied_and_displayed_but_never_block_product_creation"
    ]
    warning_propagation: Literal[
        "copy_all_source_quality_warnings_losslessly_into_product_evidence"
    ]
    recognized_reconstruction_warning_codes: tuple[
        Literal[
            "historical_membership_retrospective",
            "retrospective_price_snapshot",
        ],
        ...,
    ]
    idempotency: Literal["same_product_version_fingerprint_reuses_the_same_version"]

    @model_validator(mode="after")
    def validate_warning_codes(self) -> ProductPromotionSeed:
        if set(self.recognized_reconstruction_warning_codes) != {
            "historical_membership_retrospective",
            "retrospective_price_snapshot",
        }:
            raise ValueError("Product reconstruction disclosure codes are incomplete")
        return self


class ProductRuntimeIdentityPolicySeed(StrictModel):
    semantic_hash_rule: Literal["identity_hash_and_semantic_payload_use_identical_fields"]
    model_state_identity_fields: tuple[str, ...] = Field(min_length=1)
    recommendation_identity_fields: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_identities(self) -> ProductRuntimeIdentityPolicySeed:
        expected_model_state = {
            "product_version_id",
            "model_member_id",
            "feature_schema_id",
            "training_start",
            "training_end",
            "decision_cutoff_at",
            "asset_pool_revision_id",
            "source_signal_dataset_id",
            "state_payload_hash",
        }
        expected_recommendation = {
            "product_version_id",
            "schedule_id",
            "decision_session",
            "asset_pool_revision_id",
            "quality_gate_id",
            "signal_transformation_fingerprint",
            "product_model_state_id",
            "strategy_identity",
            "ordered_member_content",
        }
        if set(self.model_state_identity_fields) != expected_model_state:
            raise ValueError("Product Model State identity fields are incomplete")
        if set(self.recommendation_identity_fields) != expected_recommendation:
            raise ValueError("Product Recommendation identity fields are incomplete")
        return self


class ProductResearchEvidenceSeed(StrictModel):
    dataset: DatasetContractRef
    ownership: Literal["product_owned_immutable_snapshot"]
    source_experiment_identity: Literal["audit_value_only_not_a_foreign_key_or_runtime_dependency"]
    required_cost_profiles: tuple[Literal["standard_10bps_per_side", "stress_20bps_per_side"], ...]
    benchmark_source: Literal["source_market_execution_environment"]
    benchmark_identity_fields: tuple[str, ...]
    required_contents: tuple[str, ...]
    product_page_source: Literal[
        "product_owned_evidence_only_never_recompute_or_read_expired_experiment_content"
    ]

    @model_validator(mode="after")
    def validate_evidence(self) -> ProductResearchEvidenceSeed:
        if set(self.required_cost_profiles) != {
            "standard_10bps_per_side",
            "stress_20bps_per_side",
        }:
            raise ValueError("Product evidence must retain both cost profiles")
        if set(self.benchmark_identity_fields) != {
            "market_execution_environment_key",
            "benchmark_policy_key",
            "benchmark_subject_security_key",
            "benchmark_dataset_revision_id",
        }:
            raise ValueError("Product Research Evidence benchmark identity is incomplete")
        if set(self.required_contents) != {
            "resolved_research_configuration",
            "contract_release_sha256",
            "exact_research_asset_pool_selection_and_dataset_revisions",
            "factor_signal_model_strategy_schedule_and_market_environment_identities",
            "daily_gross_net_and_benchmark_paths",
            "transaction_cost_and_turnover_paths",
            "result_metrics_and_evaluation_windows",
            "quality_gate_results_and_permanent_warnings",
        }:
            raise ValueError("Product Research Evidence contents are incomplete")
        return self


class ProductDeploymentSeed(StrictModel):
    usage_profile: Literal["production_current"]
    lifecycle_states: tuple[Literal["active", "suspended"], ...]
    activation: Literal[
        "compare_and_swap_from_no_active_version_or_the_exact_previous_active_version"
    ]
    activation_permission: Literal["user_controlled_and_never_blocked_by_quality_warnings"]
    schedule_source: Literal[
        "research_methods_decision_schedule", "union_of_explicit_framework_frequencies"
    ]
    production_binding: Literal[
        "exact_activation_channel_and_all_pool_or_security_sid_subset_are_frozen_per_product_version"
    ]
    asset_selection_mapping: Literal[
        "research_all_pool_maps_to_bound_production_channel_current_membership_and_research_subset_maps_to_the_exact_security_sid_subset"
    ]
    environment_compatibility: Literal[
        "production_scope_must_match_the_source_market_instrument_family_currency_and_calendar_environment"
    ]
    current_input: Literal[
        "latest_active_production_head_resolved_and_pinned_per_decision_without_a_second_product_admission_gate"
    ]
    input_unavailability: Literal[
        "attempt_the_due_run_and_publish_no_new_recommendation_when_required_inputs_are_objectively_unavailable"
    ]
    research_input_substitution: Literal["forbidden"]
    retirement_command: Literal[
        "retired_means_verified_physical_purge_not_a_persisted_lifecycle_state"
    ]

    @model_validator(mode="after")
    def validate_lifecycle(self) -> ProductDeploymentSeed:
        if self.lifecycle_states != ("active", "suspended"):
            raise ValueError("Product lifecycle must contain only active and suspended")
        return self


class ProductModelRefreshSeed(StrictModel):
    persisted_state_dataset: DatasetContractRef
    supervised_refresh: Literal[
        "retrain_only_when_the_bound_weekly_or_monthly_decision_is_due",
        "pinned_training_preset_on_each_due_framework_decision",
    ]
    deterministic_refresh: Literal["no_fitted_state_required"]
    training_batch_retention: Literal["ephemeral_until_the_atomic_recommendation_attempt_finishes"]
    state_publication: Literal[
        "immutable_and_published_atomically_with_the_recommendation_that_uses_it"
    ]
    supervised_state_required_contents: tuple[str, ...]
    training_failure: Literal[
        "publish_no_state_and_no_recommendation_and_do_not_silently_reuse_a_prior_model"
    ]

    @model_validator(mode="after")
    def validate_model_state(self) -> ProductModelRefreshSeed:
        required = {
            "model_family_key",
            "hyperparameters",
            "feature_schema_id",
            "ordered_feature_names",
            "preprocessing_state",
            "coefficients_or_estimator_state",
            "training_window_and_cutoff",
            "exact_input_revision_ids",
            "random_seed_if_applicable",
        }
        if set(self.supervised_state_required_contents) != required:
            raise ValueError("Product Model State contents are incomplete")
        return self


class ProductRecommendationSeed(StrictModel):
    dataset: DatasetContractRef
    publication: Literal["append_only_immutable_snapshot_then_atomic_current_head_cas"]
    contents: tuple[str, ...]
    time_fields: tuple[str, ...]
    allocation_semantics: Literal[
        "strategy_target_weights_including_defense_and_reserve_not_trade_quantities"
    ]
    current_price_semantics: Literal[
        "as_traded_close_may_be_joined_for_display_only_and_never_changes_the_recommendation"
    ]
    candidate_population: Literal[
        "full_rankable_and_unrankable_production_population_with_explicit_missing_reasons"
    ]
    quality_warning_permission: Literal[
        "warnings_are_visible_and_never_block_creation_activation_or_a_run_attempt"
    ]

    @model_validator(mode="after")
    def validate_recommendation(self) -> ProductRecommendationSeed:
        if set(self.contents) != {
            "product_and_version_identity",
            "exact_production_asset_pool_and_quality_gate",
            "signal_transform_and_model_state_identity",
            "decision_schedule_and_strategy_identity",
            "full_candidate_scores_ranks_selection_and_target_weights",
            "defense_and_reserve_targets",
            "quality_warnings_and_recommendation_fingerprint",
        }:
            raise ValueError("Product Recommendation contents are incomplete")
        if self.time_fields != (
            "decision_session",
            "decision_cutoff_at",
            "data_known_at",
            "published_at",
            "effective_session",
        ):
            raise ValueError("Product Recommendation time fields are not canonical")
        return self


class ProductRetentionSeed(StrictModel):
    retained_while_product_exists: tuple[str, ...]
    transient_only: tuple[str, ...]
    retirement_scope: Literal[
        "definition_all_versions_evidence_model_states_recommendations_heads_and_product_owned_runtime_records"
    ]
    shared_upstream_data: Literal[
        "never_deleted_by_product_retirement_and_governed_by_shared_lineage_retention"
    ]
    retirement_atomicity: Literal[
        "fail_closed_until_database_rows_objects_heads_and_product_owned_payloads_are_all_absent"
    ]
    retirement_recovery: Literal["none_recreation_requires_a_new_promotion"]

    @model_validator(mode="after")
    def validate_retention(self) -> ProductRetentionSeed:
        if set(self.retained_while_product_exists) != {
            "product_definition_and_versions",
            "product_owned_research_evidence",
            "published_model_states",
            "published_recommendations",
            "deployment_state_and_current_head",
        }:
            raise ValueError("Product durable retention set is incomplete")
        if set(self.transient_only) != {
            "experiment_draft_and_browser_state",
            "model_training_matrix",
            "intermediate_signal_and_score_working_sets",
            "progress_events_retry_attempts_and_worker_logs",
        }:
            raise ValueError("Product transient retention set is incomplete")
        return self


class ProductFailurePolicySeed(StrictModel):
    partial_publication: Literal["forbidden"]
    failed_refresh_or_decision: Literal[
        "keep_the_last_successful_recommendation_visible_and_mark_it_carried_forward_degraded"
    ]
    no_prior_success: Literal["recommendation_unavailable_never_fabricate_or_use_research_output"]
    stale_model_fallback: Literal["forbidden"]
    head_replacement: Literal[
        "only_a_complete_contract_valid_recommendation_may_replace_the_current_head"
    ]


class ProductTimingRuntimeSeed(StrictModel):
    state_dataset: DatasetContractRef
    observation_schedule: Literal["every_completed_legal_market_session"]
    parent_policy: Literal["latest_legal_parent_target_until_next_parent_rebalance"]
    publication: Literal["daily_checkpoint_target_and_head_in_one_transaction"]
    unchanged_state: Literal["persist_observation_without_new_rebalance_intent"]
    revision_policy: Literal["append_only_consumed_history_corrections_require_explicit_rebuild"]
    catchup_policy: Literal["ordered_sessions_stop_at_first_failure"]
    concurrency: Literal["immutable_version_and_compare_and_swap_head"]
    history_origin: Literal["explicit_immutable_start_session_independent_of_rolling_window"]
    production_inputs: Literal[
        "passed_refreshed_head_separate_anchor_selection_exact_factor_revision"
    ]
    parent_evidence: Literal["product_owned_snapshot_and_frozen_rotation_parent_configuration"]
    storage_tables: tuple[
        Literal["product.timing_configuration", "product.timing_daily_state"], ...
    ]

    @model_validator(mode="after")
    def validate_storage(self) -> ProductTimingRuntimeSeed:
        if self.storage_tables != ("product.timing_configuration", "product.timing_daily_state"):
            raise ValueError("Timing runtime requires configuration and immutable daily storage")
        return self


class ProductFrameworkRuntimeSeed(StrictModel):
    configuration_schema: Literal["migratory_bird.product_framework_configuration.v0.25"]
    input_binding: Literal["investment_and_each_signal_source_pinned_independently"]
    execution: Literal[
        "shared_framework_target_engine_and_original_product_publication_transaction"
    ]
    evidence: Literal["both_costs_full_paths_targets_trades_holdings_metrics_models_and_lineage"]
    retirement: Literal[
        "verified_archive_of_all_versions_then_unchanged_product_guard_and_dependency_order"
    ]
    substitution: Literal[
        "explicit_new_experiment_with_original_and_replacement_recorded_never_relabel_original"
    ]


class FactorOwnedProductRuntimeSeed(StrictModel):
    configuration_schema: Literal["migratory_bird.product_framework_configuration.v0.26"]
    input_binding: Literal["investment_and_factor_owned_inputs_pinned_independently"]
    execution: Literal[
        "shared_framework_target_engine_and_original_product_publication_transaction"
    ]
    evidence: Literal["both_costs_full_paths_targets_trades_holdings_metrics_models_and_lineage"]
    retirement: Literal[
        "verified_archive_of_all_versions_then_unchanged_product_guard_and_dependency_order"
    ]
    substitution: Literal[
        "explicit_new_experiment_with_original_and_replacement_recorded_never_relabel_original"
    ]


class ProductRegistry(StrictModel):
    schema_version: Literal[
        "v0.24.products.v3", "v0.25.products.v1", "v0.26.products.v1", "v0.30.products.v1"
    ]
    contract_kind: Literal["products"]
    contract_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    scope: ProductScopeSeed
    identity: ProductIdentitySeed
    runtime_identity_policy: ProductRuntimeIdentityPolicySeed
    promotion: ProductPromotionSeed
    research_evidence: ProductResearchEvidenceSeed
    deployment: ProductDeploymentSeed
    model_refresh: ProductModelRefreshSeed
    recommendation: ProductRecommendationSeed
    retention: ProductRetentionSeed
    failure_policy: ProductFailurePolicySeed
    deployment_candidates: tuple[RotationProductCandidateSeed, ...] = ()
    timing_runtime: ProductTimingRuntimeSeed | None = None
    framework_runtime: ProductFrameworkRuntimeSeed | FactorOwnedProductRuntimeSeed | None = None

    @model_validator(mode="after")
    def validate_candidates(self) -> ProductRegistry:
        keys = [item.product_key for item in self.deployment_candidates]
        if len(keys) != len(set(keys)):
            raise ValueError("Product candidate keys are duplicated")
        if keys and self.schema_version not in {
            "v0.25.products.v1",
            "v0.26.products.v1",
            "v0.30.products.v1",
        }:
            raise ValueError("Deployment candidates require the new Product schema")
        if self.timing_runtime is not None and self.schema_version not in {
            "v0.25.products.v1",
            "v0.26.products.v1",
            "v0.30.products.v1",
        }:
            raise ValueError("Daily timing persistence requires the new Product schema")
        return self

    def validate_dependencies(
        self,
        *,
        data_contracts: Mapping[str, object],
        assets: Mapping[str, object],
        factors: Mapping[str, object],
        research_methods: Mapping[str, object],
    ) -> None:
        factor_defs = {
            str(item["definition_id"]): item for item in _mapping_items(factors, "definitions")
        }
        model_defs = {
            str(item["family_key"]): item for item in _mapping_items(research_methods, "models")
        }
        timing_keys = (
            {
                str(item["method_key"])
                for item in _mapping_items(research_methods, "market_timing_methods")
            }
            if "market_timing_methods" in research_methods
            else set()
        )
        for candidate in self.deployment_candidates:
            parent = candidate.parent
            if not set(parent.factor_definition_ids) <= set(factor_defs):
                raise ValueError("Product candidate references an unknown Factor")
            model = model_defs.get(parent.model_family_key)
            if model is None:
                raise ValueError("Product candidate references an unknown Model")
            if parent.training_preset_key is not None:
                presets = model.get("training_preset_keys")
                targets = model.get("target_keys")
                if (
                    not isinstance(presets, list)
                    or not isinstance(targets, list)
                    or parent.training_preset_key not in presets
                    or parent.target_key not in targets
                ):
                    raise ValueError("Product candidate Model training or target is incompatible")
            if candidate.timing is not None:
                timing = candidate.timing
                if timing.method_key not in timing_keys:
                    raise ValueError("Product candidate references an unknown timing method")
                definition = factor_defs.get(timing.factor_definition_id)
                if definition is None or definition["entity_axis"] != "security_panel":
                    raise ValueError("Product timing requires an asset-neutral Security factor")
        datasets = {str(item["key"]): item for item in _mapping_items(data_contracts, "datasets")}
        for ref in (
            self.research_evidence.dataset,
            self.model_refresh.persisted_state_dataset,
            self.recommendation.dataset,
            *((self.timing_runtime.state_dataset,) if self.timing_runtime is not None else ()),
        ):
            dataset = datasets.get(ref.dataset_key)
            if dataset is None:
                raise ValueError(f"Product references an unknown Dataset: {ref.dataset_key}")
            profiles = dataset.get("allowed_usage_profiles")
            if not isinstance(profiles, list) or ref.usage_profile not in profiles:
                raise ValueError(
                    f"Product Dataset {ref.dataset_key} does not allow {ref.usage_profile}"
                )
            fields = {str(field["name"]) for field in _mapping_items(dataset, "fields")}
            missing = set(ref.required_fields) - fields
            if missing:
                raise ValueError(
                    f"Product Dataset {ref.dataset_key} omits fields: {sorted(missing)}"
                )

        profiles = {
            str(item["key"]): item for item in _mapping_items(assets, "consumption_profiles")
        }
        if "research_backtest" not in profiles or "production_current" not in profiles:
            raise ValueError("Product requires both Asset consumption profiles")
        asset_entities = {str(item["key"]): item for item in _mapping_items(assets, "entities")}
        asset_pool_release = asset_entities.get("asset_pool_release")
        if asset_pool_release is None:
            raise ValueError("Product requires the Asset Pool Release entity")
        asset_release_fields = {
            str(field["name"]) for field in _mapping_items(asset_pool_release, "fields")
        }
        if "asset_pool_revision_id" not in asset_release_fields or (
            "research_asset_pool_revision_id" not in self.identity.semantic_identity_fields
        ):
            raise ValueError("Product Version does not bind an exact research Asset Pool revision")

        materialization = factors.get("materialization_contract")
        if not isinstance(materialization, Mapping) or "production_current" not in (
            materialization.get("usage_profiles") or []
        ):
            raise ValueError("Product requires production-current Factor materialization")

        retention = research_methods.get("experiment_retention")
        if not isinstance(retention, Mapping) or retention.get("product_promotion") != (
            "allowed_only_by_atomic_copy_into_product_owned_evidence"
        ):
            raise ValueError("Research Methods do not authorize canonical Product promotion")
        schedules = {
            str(item["schedule_key"])
            for item in _mapping_items(research_methods, "decision_schedules")
        }
        if schedules != (
            {"daily", "weekly", "monthly"} if self.framework_runtime else {"weekly", "monthly"}
        ):
            raise ValueError("Product requires the canonical weekly and monthly schedules")
        backtest = research_methods.get("backtest_policy")
        if not isinstance(backtest, Mapping):
            raise ValueError("Product requires the Research Backtest Policy")
        cost_profiles = {
            str(item["profile_key"]) for item in _mapping_items(backtest, "cost_profiles")
        }
        if cost_profiles != set(self.research_evidence.required_cost_profiles):
            raise ValueError("Product evidence cost profiles differ from Research Methods")
        active_environments = tuple(
            item
            for item in _mapping_items(research_methods, "market_execution_environments")
            if item.get("runtime_status") == "active"
        )
        if not active_environments or any(
            not str(item.get("benchmark_policy_key", "")).strip()
            or not str(item.get("benchmark_subject_security_key", "")).strip()
            for item in active_environments
        ):
            raise ValueError("Product requires a benchmark identity for every active environment")

        model_state_fields = {
            str(field["name"])
            for field in _mapping_items(
                datasets[self.model_refresh.persisted_state_dataset.dataset_key], "fields"
            )
        }
        if not set(self.runtime_identity_policy.model_state_identity_fields) <= (
            model_state_fields
        ):
            raise ValueError("Product Model State identity names an unknown Dataset field")
        recommendation_fields = {
            str(field["name"])
            for field in _mapping_items(datasets[self.recommendation.dataset.dataset_key], "fields")
        }
        persisted_recommendation_identity = set(
            self.runtime_identity_policy.recommendation_identity_fields
        ) - {"ordered_member_content"}
        if not persisted_recommendation_identity <= recommendation_fields:
            raise ValueError("Product Recommendation identity names an unknown Dataset field")


def load_product_registry(
    path: Path,
    *,
    data_contracts_path: Path | None = None,
    assets_path: Path | None = None,
    factors_path: Path | None = None,
    research_methods_path: Path | None = None,
) -> ProductRegistry:
    try:
        registry = ProductRegistry.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValueError(f"Product Registry does not exist: {path}") from error
    release_root = path.resolve().parents[1]
    paths = (
        data_contracts_path
        or release_root / "catalogs" / f"data_contracts.v{registry.contract_version}.json",
        assets_path or release_root / "registries" / f"assets.v{registry.contract_version}.json",
        factors_path or release_root / "registries" / f"factors.v{registry.contract_version}.json",
        research_methods_path
        or release_root / "registries" / f"research_methods.v{registry.contract_version}.json",
    )
    try:
        data_contracts, assets, factors, research_methods = (
            json.loads(item.read_text(encoding="utf-8")) for item in paths
        )
    except FileNotFoundError as error:
        raise ValueError(
            "Products require the v0.24 Data, Asset, Factor, and Research Method Contracts"
        ) from error
    registry.validate_dependencies(
        data_contracts=data_contracts,
        assets=assets,
        factors=factors,
        research_methods=research_methods,
    )
    return registry


@lru_cache(maxsize=1)
def current_product_registry() -> ProductRegistry:
    return load_product_registry(runtime_contract_release().component_path("products"))


def _mapping_items(document: Mapping[str, object], key: str) -> tuple[Mapping[str, object], ...]:
    value = document.get(key)
    if not isinstance(value, list) or not all(isinstance(item, Mapping) for item in value):
        raise ValueError(f"v0.24 dependency document has an invalid {key} collection")
    return tuple(value)
