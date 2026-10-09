from __future__ import annotations

import json
import re
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from style_rotation.catalog.framework_contract import (
    FactorOwnedResearchPolicy,
    FrameworkResearchPolicy,
)
from style_rotation.catalog.research_contract_types import (
    DatasetFieldRefSeed,
    DefenseAllocationPolicySeed,
    DefenseSeed,
    DefenseTimingInputPolicySeed,
    DefenseTimingRuleSeed,
    MarketTimingMethodSeed,
    PresetSeed,
    RspSpy63RelativeStrengthExposureRuleSeed,
    StrategyParameterPresetSeed,
    TargetSeed,
)
from style_rotation.config.runtime_release import runtime_contract_release
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.core.contract_types import StrictModel


class DecisionScheduleSeed(StrictModel):
    schedule_key: Literal["daily", "weekly", "monthly"]
    frequency: Literal["daily", "weekly", "monthly"]
    observation_grid: Literal["market_environment_completed_session_daily"]
    decision_rule: Literal[
        "every_completed_legal_market_session",
        "last_completed_session_of_iso_week",
        "last_completed_session_of_calendar_month",
    ]
    decision_cutoff: Literal["after_completed_session"]
    execution_rule: Literal["next_common_session_open_adj"]

    @model_validator(mode="after")
    def validate_key(self) -> DecisionScheduleSeed:
        if self.schedule_key != self.frequency:
            raise ValueError("Decision Schedule key and frequency must match")
        return self


class MarketExecutionEnvironmentSeed(StrictModel):
    """One compact, versioned experiment configuration and dispatch boundary."""

    environment_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    market_key: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,31}$")
    applicable_instrument_families: tuple[str, ...] = Field(min_length=1)
    supported_currencies: tuple[str, ...] = Field(min_length=1)
    supported_calendar_keys: tuple[str, ...] = Field(min_length=1)
    calendar_dataset_role: Literal["calendar"]
    valuation_dataset_role: Literal["valuation_market"]
    benchmark_dataset_role: Literal["benchmark_market"]
    benchmark_subject_security_key: str | None = Field(default=None, min_length=1)
    benchmark_policy_key: Literal[
        "spy_total_return",
        "csi300_total_return_510300",
    ]
    uninvested_cash_policy_key: Literal["constant_nav_one_v1"]
    backtest_policy_key: Literal["daily_self_financing_total_return_v1"]
    settlement_policy_key: Literal[
        "same_session_position_resale_allowed_v1",
        "cn_etf_security_t_plus_one_v1",
    ]
    execution_constraint_policy_key: Literal[
        "asset_state_bidirectional_v1",
        "cn_etf_daily_suspension_and_directional_price_limit_v1",
    ]
    cost_profile_keys: tuple[Literal["standard_10bps_per_side", "stress_20bps_per_side"], ...]
    runtime_status: Literal["active", "declared"]
    implementation_key: str = Field(min_length=1, max_length=240)

    @model_validator(mode="after")
    def validate_scope(self) -> MarketExecutionEnvironmentSeed:
        for label, values, pattern in (
            (
                "instrument families",
                self.applicable_instrument_families,
                r"[a-z][a-z0-9_]{1,63}",
            ),
            ("currencies", self.supported_currencies, r"[A-Z]{3}"),
            ("calendar keys", self.supported_calendar_keys, r"[A-Z][A-Z0-9_]{1,31}"),
        ):
            if values != tuple(sorted(set(values))):
                raise ValueError(f"Market Execution Environment {label} are not canonical")
            if any(re.fullmatch(pattern, value) is None for value in values):
                raise ValueError(f"Market Execution Environment {label} contain an invalid key")
        if self.cost_profile_keys != (
            "standard_10bps_per_side",
            "stress_20bps_per_side",
        ):
            raise ValueError("Market Execution Environment cost profiles are incomplete")
        if self.runtime_status == "active" and self.benchmark_subject_security_key is None:
            raise ValueError("Active Market Execution Environment lacks a benchmark subject")
        return self


class ResearchQualityFloorSeed(StrictModel):
    quality_floor_key: Literal["configuration_complete_research_v2"]
    usage_profile: Literal["research_backtest"]
    required_asset_gate_status: Literal["passed"]
    maximum_blocker_count: Literal[0]
    membership_semantics: Literal["pit_or_evidence_backed_historical_reconstruction"]
    membership_change_evidence: Literal["confirmed_or_disclosed_evidence_backed_reconstruction"]
    security_resolution: Literal["exactly_one_security_for_every_member"]
    selectable_path_market_data: Literal["complete_adjusted_ohlcv_without_synthetic_fill"]
    fixed_member_count: Literal[False]
    warning_policy: Literal["permit_only_with_bias_and_source_disclosure"]
    result_grade_without_proven_pit: Literal["research_grade_reconstructed"]
    pit_claim_policy: Literal["never_infer_from_coverage_or_member_count"]
    historical_membership_population_floor_ratio: Literal["0.580000000000000000"]
    minimum_factor_coverage_ratio: Literal["0.900000000000000000"]
    dynamic_pool_algorithm_key: Literal["dynamic_time_local_pool_v1"]
    strict_subset_algorithm_key: Literal["strict_fixed_subset_v1"]
    dynamic_pool_quality_rule: Literal[
        "factor_coverage_through_model_readiness_and_each_decision_member_coverage_from_start"
    ]
    all_pool_semantics: Literal[
        "time_local_quality_admitted_membership_with_dynamic_entry_and_exit"
    ]
    subset_semantics: Literal["fixed_security_whitelist_intersected_with_time_local_membership"]
    subset_start_rule: Literal["every_selected_security_complete_through_factor_and_model_warmup"]
    subset_post_start_rule: Literal[
        "fixed_whitelist_intersect_time_local_membership_without_unselected_replacement"
    ]


class ExperimentWindowPolicySeed(StrictModel):
    policy_key: Literal["backend_resolved_research_window_v2"]
    readiness_owner: Literal[
        "experiment_runtime_after_exact_asset_factor_model_and_strategy_selection"
    ]
    asset_fact_inputs: tuple[
        Literal["asset_pool_revision_id"],
        Literal["membership_revision_id"],
        Literal["research_asset_state_intervals"],
        Literal["listing_validity"],
        Literal["market_data_coverage_and_continuity"],
        Literal["tradability_and_valuation_state"],
        Literal["lifecycle_evidence"],
    ]
    asset_layer_forbidden_inputs: tuple[
        Literal["fixed_factor_warmup"],
        Literal["fixed_model_readiness"],
        Literal["fixed_strategy_breadth"],
        Literal["fixed_requested_start"],
    ]
    configuration_readiness_rule: Literal[
        "derive_from_exact_selected_assets_factors_models_strategies_benchmark_and_defense_inputs"
    ]
    request_mode: Literal["backend_generated_opaque_choice"]
    free_form_start_date: Literal["forbidden"]
    asset_selection_modes: tuple[Literal["all_pool"], Literal["subset"]]
    default_choice_rule: Literal["earliest_complete"]
    choice_generation: Literal[
        "earliest_complete_then_first_complete_session_of_each_later_calendar_year"
    ]
    readiness_rule: Literal[
        "all_selected_factor_signal_target_model_schedule_benchmark_and_execution_inputs_ready"
    ]
    dataset_coverage_rule: Literal[
        "factor_roles_cover_input_history_result_roles_cover_requested_window"
    ]
    result_comparison_start_rule: Literal[
        "requested_start_cash_strategy_and_benchmark_normalized_to_one"
    ]
    invalid_or_stale_choice: Literal["reject_without_silent_date_shift"]
    requested_end_rule: Literal["latest_common_completed_session_or_earlier_backend_choice"]
    resolver_outputs: tuple[str, ...]
    quality_floor: ResearchQualityFloorSeed

    @model_validator(mode="after")
    def validate_window_policy(self) -> ExperimentWindowPolicySeed:
        if self.asset_selection_modes != ("all_pool", "subset"):
            raise ValueError("Research Window must publish both asset selection modes")
        if set(self.asset_fact_inputs) != {
            "asset_pool_revision_id",
            "membership_revision_id",
            "research_asset_state_intervals",
            "listing_validity",
            "market_data_coverage_and_continuity",
            "tradability_and_valuation_state",
            "lifecycle_evidence",
        }:
            raise ValueError("Research Window asset facts are incomplete")
        expected_outputs = {
            "requested_start",
            "requested_end",
            "input_history_start",
            "first_factor_ready_session",
            "first_model_prediction_session",
            "first_decision_session",
            "first_execution_session",
            "last_valid_decision_session",
            "last_valid_execution_session",
            "result_end_session",
        }
        if set(self.resolver_outputs) != expected_outputs:
            raise ValueError("Research Window resolver outputs are incomplete")
        return self


class SignalPolicySeed(StrictModel):
    policy_key: Literal["factor_signal_transform_pipeline_v1"]
    input_dataset_field_ref: DatasetFieldRefSeed
    context_input_dataset_field_ref: DatasetFieldRefSeed
    output_dataset_field_ref: DatasetFieldRefSeed
    allowed_transform_keys: tuple[
        Literal["cs_rank", "cs_zscore", "signed_view", "threshold_state", "cross_event"],
        ...,
    ]
    operator_keys_by_transform: dict[
        Literal["cs_rank", "cs_zscore", "signed_view", "threshold_state", "cross_event"],
        str,
    ]
    transform_order: Literal["explicit_and_fingerprinted"]
    continuous_rank_ties: Literal["average_rank"]
    continuous_rank_range: Literal["minus_one_to_one"]
    direction_application: Literal["after_continuous_normalization"]
    context_broadcast: Literal["explicit_only"]
    missing_policy: Literal["preserve_reason_then_fail_at_exact_model_admission"]
    identity_fields: tuple[str, ...]

    @model_validator(mode="after")
    def validate_signal_policy(self) -> SignalPolicySeed:
        if set(self.allowed_transform_keys) != {
            "cs_rank",
            "cs_zscore",
            "signed_view",
            "threshold_state",
            "cross_event",
        }:
            raise ValueError("Signal transform policy is incomplete")
        if set(self.operator_keys_by_transform) != set(self.allowed_transform_keys):
            raise ValueError("Every Signal transform must bind one Factor operator")
        if len(set(self.operator_keys_by_transform.values())) != len(
            self.operator_keys_by_transform
        ):
            raise ValueError("Signal transforms must bind distinct Factor operators")
        if set(self.identity_fields) != {
            "source_factor_definition_id",
            "source_factor_expression_fingerprint",
            "asset_pool_revision_id",
            "source_factor_dataset_id",
            "ordered_transform_document",
        }:
            raise ValueError("Signal identity is incomplete")
        return self


class FoldPolicySeed(StrictModel):
    fold_policy_key: Literal["daily_expanding_126_21_21_v1"]
    observation_grid: Literal["market_environment_completed_session_daily"]
    group_axis: Literal["completed_session"]
    fold_mode: Literal["expanding_walk_forward"]
    minimum_train_groups: Literal[126]
    validation_groups: Literal[21]
    prediction_groups: Literal[21]
    embargo_groups: Literal[0]
    random_split: Literal[False]
    target_maturity_rule: Literal["target_known_at_not_after_fold_cutoff"]
    validation_role: Literal["diagnostic_only_never_refit_or_select_on_prediction_rows"]
    validation_publication_rule: Literal[
        "publish_diagnostics_without_mutating_preset_or_model_state"
    ]
    refit_rule: Literal["never_refit_on_validation_or_prediction_rows"]
    prediction_rule: Literal["strict_out_of_fold"]


class ResearchRunPipelineSeed(StrictModel):
    policy_key: Literal["shared_daily_model_then_schedule_branch_v1"]
    stage_order: tuple[str, ...]
    frequency_independent_stages: tuple[str, ...]
    frequency_dependent_stages: tuple[str, ...]
    factor_reuse: Literal["reuse_exact_long_term_revision_else_compute_missing_partitions_once"]
    model_reuse: Literal["fit_and_score_once_per_exact_training_context_across_schedules"]
    progress_source: Literal["backend_run_state"]
    progress_event_fields: tuple[str, ...]
    navigation_policy: Literal["frontend_navigation_must_not_delete_backend_run_state"]
    branch_graph_rule: Literal[
        "shared_upstream_nodes_execute_once_then_schedule_and_cost_branches_use_exact_parent_ids"
    ]
    stage_failure_policy: Literal[
        "continue_independent_siblings_block_descendants_and_mark_task_incomplete"
    ]
    incomplete_task_result_policy: Literal[
        "successful_branches_remain_visible_but_product_promotion_is_forbidden"
    ]

    @model_validator(mode="after")
    def validate_pipeline(self) -> ResearchRunPipelineSeed:
        expected_order = (
            "resolve_inputs",
            "resolve_window",
            "resolve_or_materialize_factors",
            "materialize_signals",
            "assemble_training_context",
            "train_and_score_daily_model",
            "sample_decision_schedule",
            "build_strategy_targets",
            "simulate_backtest",
            "evaluate_results",
        )
        if self.stage_order != expected_order:
            raise ValueError("Research Run stage order is not canonical")
        if self.frequency_independent_stages != expected_order[:6]:
            raise ValueError("Daily upstream stages must be frequency independent")
        if self.frequency_dependent_stages != expected_order[6:]:
            raise ValueError("Only schedule and downstream stages may own frequency")
        if set(self.progress_event_fields) != {
            "experiment_run_id",
            "stage_key",
            "completed_units",
            "total_units",
            "status",
            "updated_at",
        }:
            raise ValueError("Research Run progress fields are incomplete")
        return self


class ExperimentRetentionSeed(StrictModel):
    draft_retention: Literal["current_browser_session_only"]
    run_input_retention: Literal["current_browser_session_only"]
    intermediate_retention: Literal["ephemeral_rebuildable_until_session_expiry"]
    result_retention: Literal["ephemeral_until_session_expiry"]
    operational_telemetry: Literal["may_retain_non_research_content_metrics_and_errors"]
    product_promotion: Literal["allowed_only_by_atomic_copy_into_product_owned_evidence"]


class ResearchRuntimeIdentityPolicySeed(StrictModel):
    semantic_hash_rule: Literal["identity_hash_and_semantic_payload_use_identical_fields"]
    training_context_identity_fields: tuple[str, ...] = Field(min_length=1)
    training_context_forbidden_fields: tuple[str, ...] = Field(min_length=1)
    model_score_identity_fields: tuple[str, ...] = Field(min_length=1)
    decision_schedule_identity_fields: tuple[str, ...] = Field(min_length=1)
    compiled_cell_request_rule: Literal["compile_time_cell_request_id_is_not_an_experiment_run_id"]
    strategy_target_identity_fields: tuple[str, ...] = Field(min_length=1)
    strategy_target_forbidden_fields: tuple[str, ...] = Field(min_length=1)
    experiment_run_identity_resolution: Literal[
        "create_only_after_all_exact_upstream_and_execution_bindings_resolve"
    ]
    cost_branch_rule: Literal[
        "cost_profiles_share_one_cost_neutral_strategy_target_then_create_distinct_experiment_runs"
    ]
    frequency_reuse_rule: Literal[
        "same_training_context_and_daily_score_different_decision_schedule_only"
    ]
    training_batch_publication_rule: Literal["experiment_local_columnar_not_lineage_artifact"]

    @model_validator(mode="after")
    def validate_identity_boundaries(self) -> ResearchRuntimeIdentityPolicySeed:
        if set(self.training_context_identity_fields) & set(self.training_context_forbidden_fields):
            raise ValueError("Training identity fields conflict with forbidden fields")
        if "frequency" in self.training_context_identity_fields:
            raise ValueError("Decision frequency cannot identify model training")
        if "frequency" not in self.decision_schedule_identity_fields:
            raise ValueError("Decision frequency must belong to schedule identity")
        required_target_identity = {
            "contract_release_sha256",
            "market_execution_environment_key",
            "asset_pool_revision_id",
            "source_score_dataset_id",
            "strategy_definition_and_preset",
            "decision_schedule_id",
            "resolved_window",
            "execution_market_data_binding_id",
            "lifecycle_evidence_fingerprints",
        }
        if set(self.strategy_target_identity_fields) != required_target_identity:
            raise ValueError("Strategy Target identity is incomplete")
        if set(self.strategy_target_forbidden_fields) != {
            "cell_request_id",
            "experiment_run_id",
            "cost_profile_key",
        }:
            raise ValueError("Strategy Target forbidden identity fields are incomplete")
        if set(self.strategy_target_identity_fields) & set(self.strategy_target_forbidden_fields):
            raise ValueError("Strategy Target identity includes a forbidden branch field")
        return self


class TransactionCostProfileSeed(StrictModel):
    profile_key: Literal["standard_10bps_per_side", "stress_20bps_per_side"]
    basis_points_per_side: Literal[10, 20]
    applies_to: Literal["each_buy_and_sell_notional_once"]
    cost_formula: Literal["gross_traded_notional_times_bps_div_10000"]
    round_trip_interpretation: Literal["two_sides_no_additional_multiplier"]
    cost_scope: Literal["all_in_linear_execution_friction"]

    @model_validator(mode="after")
    def validate_cost_profile(self) -> TransactionCostProfileSeed:
        expected = {
            "standard_10bps_per_side": 10,
            "stress_20bps_per_side": 20,
        }
        if expected[self.profile_key] != self.basis_points_per_side:
            raise ValueError("Transaction Cost profile key and bps differ")
        return self


class BenchmarkPolicySeed(StrictModel):
    resolution_rule: Literal["from_resolved_market_execution_environment"]
    price_field_ref: DatasetFieldRefSeed
    return_semantics: Literal["system_total_return_close_adj"]
    holding_policy: Literal["buy_and_hold"]
    primary_series_cost_policy: Literal["frictionless"]
    initialization: Literal["normalize_to_one_at_requested_start"]


class BacktestPolicySeed(StrictModel):
    policy_key: Literal["daily_self_financing_total_return_v1"]
    strategy_target_field_ref: DatasetFieldRefSeed
    execution_price_field_ref: DatasetFieldRefSeed
    valuation_price_field_ref: DatasetFieldRefSeed
    output_dataset_field_refs: tuple[DatasetFieldRefSeed, ...]
    initial_wealth: Literal["1.000000000000000000"]
    execution_rule: Literal["next_common_session_open_adj_after_decision_close"]
    valuation_rule: Literal["daily_system_total_return_close_adj"]
    corporate_action_rule: Literal["already_in_adjusted_coordinate_never_apply_twice"]
    self_financing: Literal[True]
    missing_or_unpriced_holding: Literal[
        "carry_last_legal_close_only_with_frozen_or_lifecycle_evidence_else_fail"
    ]
    frozen_holding_rule: Literal[
        "preserve_position_and_retry_each_completed_market_session_until_filled_or_superseded"
    ]
    untradeable_new_selection_rule: Literal[
        "preserve_original_target_leave_unfilled_notional_in_cash_and_retry_without_rank_substitution"
    ]
    pending_target_expiry_rule: Literal[
        "next_strategy_target_supersedes_every_unfilled_order_from_the_prior_target"
    ]
    daily_bar_fill_rule: Literal[
        "all_or_nothing_at_open_adj_when_direction_is_tradable_else_zero_fill"
    ]
    blocked_order_capital_rule: Literal[
        "blocked_positions_have_priority_leave_unavailable_buy_budget_in_cash_never_add_leverage"
    ]
    defense_constraint_rule: Literal[
        "preserve_frozen_exposure_and_move_tradable_sleeve_as_close_as_possible"
    ]
    lifecycle_settlement_rule: Literal[
        "apply_complete_evidence_on_actual_settlement_session_else_fail"
    ]
    strategy_target_consumption_rule: Literal[
        "consume_declared_positions_slot_shares_and_candidate_priority_without_top_k_reselection"
    ]
    selection_buffer_state_rule: Literal[
        "resolve_half_k_retention_from_actual_pretrade_holdings_not_prior_target_intent"
    ]
    boundary_tie_execution_rule: Literal[
        "preserve_declared_fractional_slot_shares_at_selection_boundary"
    ]
    result_path_initialization: Literal[
        "emit_requested_start_cash_baseline_at_wealth_one_before_first_execution"
    ]
    first_execution_return_policy: Literal[
        "apply_initial_trade_cost_and_open_to_close_return_on_following_execution_session"
    ]
    turnover_formula: Literal["one_way_is_half_sum_absolute_weight_change"]
    cost_profiles: tuple[TransactionCostProfileSeed, ...]
    primary_cost_profile_key: Literal["standard_10bps_per_side"]
    required_sensitivity_profile_keys: tuple[Literal["stress_20bps_per_side"], ...]
    benchmark: BenchmarkPolicySeed
    reported_strategy_series: tuple[Literal["gross_nav", "net_nav"], ...]
    experiment_identity_fields: tuple[str, ...]

    @model_validator(mode="after")
    def validate_backtest_policy(self) -> BacktestPolicySeed:
        profiles = {item.profile_key for item in self.cost_profiles}
        if profiles != {"standard_10bps_per_side", "stress_20bps_per_side"}:
            raise ValueError("Backtest must publish standard and stress cost profiles")
        if self.required_sensitivity_profile_keys != ("stress_20bps_per_side",):
            raise ValueError("Backtest must require the 20 bps stress result")
        expected_outputs = {
            ("backtest_result", "gross_nav"),
            ("backtest_result", "net_nav"),
            ("backtest_result", "benchmark_nav"),
            ("backtest_result", "buy_notional_fraction"),
            ("backtest_result", "sell_notional_fraction"),
            ("backtest_result", "gross_traded_fraction"),
            ("backtest_result", "one_way_turnover"),
            ("backtest_result", "transaction_cost_fraction"),
            ("backtest_result", "target_risk_weight"),
            ("backtest_result", "achieved_risk_weight"),
            ("backtest_result", "reserve_weight"),
            ("backtest_result", "frozen_position_count"),
            ("backtest_result", "execution_shortfall_count"),
            ("backtest_result", "execution_constraint_reason"),
            ("backtest_result", "reserve_rate_staleness_days"),
            ("backtest_result", "reserve_rate_quality_status"),
        }
        if {
            (item.dataset_key, item.field_name) for item in self.output_dataset_field_refs
        } != expected_outputs:
            raise ValueError("Backtest output references are incomplete")
        required_identity = {
            "contract_release_sha256",
            "market_execution_environment_key",
            "asset_pool_revision_id",
            "factor_dataset_ids",
            "signal_fingerprints",
            "training_context_id",
            "model_score_dataset_id",
            "model_definition_and_preset",
            "strategy_definition_and_preset",
            "strategy_target_id",
            "defense_definition_and_factor",
            "decision_schedule_id",
            "resolved_window",
            "backtest_policy_key",
            "benchmark_data_binding_id",
            "cost_profile_key",
            "reserve_rate_data_binding_id",
            "lifecycle_evidence_fingerprints",
        }
        if set(self.experiment_identity_fields) != required_identity:
            raise ValueError("Backtest experiment identity is incomplete")
        return self


class ModelDefinitionSeed(StrictModel):
    family_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str = Field(min_length=1, max_length=240)
    algorithm_identity: str = Field(min_length=1)
    objective_semantics: dict[str, object]
    output_semantics: dict[str, object]
    version_number: Literal[1]
    execution_mode: Literal["deterministic", "supervised"]
    implementation_key: str = Field(min_length=1, max_length=240)
    input_dataset_field_ref: DatasetFieldRefSeed
    output_dataset_field_ref: DatasetFieldRefSeed
    minimum_inputs: int = Field(ge=1)
    maximum_inputs: int = Field(ge=1)
    ordering_policy: Literal["explicit_input_order"]
    input_policy: dict[str, object]
    compatibility_policy: dict[str, object]
    missing_policy: dict[str, object]
    tie_policy: dict[str, object]
    parameter_preset_keys: tuple[str, ...] = ()
    target_keys: tuple[str, ...] = ()
    training_preset_keys: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_axes(self) -> ModelDefinitionSeed:
        if self.maximum_inputs < self.minimum_inputs:
            raise ValueError("Model maximum_inputs must cover minimum_inputs")
        if self.execution_mode == "deterministic":
            if self.target_keys or self.training_preset_keys:
                raise ValueError("Deterministic models cannot declare training axes")
        elif not self.target_keys or not self.training_preset_keys:
            raise ValueError("Supervised models require target and training axes")
        return self


class OwnedPresetSeed(PresetSeed):
    model_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")


class SharedTargetSeed(TargetSeed):
    price_field_ref: DatasetFieldRefSeed
    observation_cohort_rule: Literal["eligibility_is_frozen_at_observation_session"]
    outcome_projection_rule: Literal[
        "project_same_pinned_market_revision_beyond_membership_exit_without_feature_exposure"
    ]
    terminal_outcome_rule: Literal[
        "use_legal_post_membership_price_or_complete_lifecycle_settlement_evidence"
    ]
    incomplete_outcome_rule: Literal[
        "exclude_row_with_explicit_reason_never_impute_or_shift_horizon"
    ]
    feature_leakage_rule: Literal["future_membership_price_and_lifecycle_evidence_are_label_only"]


class ResultEvaluationWindowSeed(StrictModel):
    ordinal: int = Field(ge=0)
    window_key: Literal[
        "full_history",
        "trailing_10_years",
        "trailing_4_years",
        "trailing_1_year",
    ]
    trailing_calendar_years: int | None = Field(default=None, ge=1)
    initialization_policy: Literal["source_path", "carry_in"]
    public: bool

    @model_validator(mode="after")
    def validate_window(self) -> ResultEvaluationWindowSeed:
        if self.window_key == "full_history":
            if self.trailing_calendar_years is not None:
                raise ValueError("Full-history evaluation cannot declare trailing years")
            if self.initialization_policy != "source_path":
                raise ValueError("Full-history evaluation must retain source initialization")
        elif self.trailing_calendar_years is None:
            raise ValueError("Trailing evaluation windows require a calendar-year count")
        elif self.initialization_policy != "carry_in":
            raise ValueError("Trailing evaluation windows require carry-in initialization")
        return self


class ResultEvaluationPolicySeed(StrictModel):
    methodology_key: Literal["result_interval_carry_in_v1"]
    as_of_basis: Literal["source_result_effective_end"]
    source_path_basis: Literal["complete_strategy_and_benchmark_nav"]
    risk_free_basis: Literal["reserve_balance_accrual_intervals"]
    risk_free_interval_rule: Literal["resolved_environment_cash_return_for_the_same_interval"]
    sharpe_excess_return_rule: Literal["daily_net_nav_return_minus_same_interval_reserve_return"]
    input_dataset_field_refs: tuple[DatasetFieldRefSeed, ...] = Field(min_length=1)
    annualization_calendar_days: Literal["365.2425"]
    annualization_trading_sessions: Literal[252]
    full_history_first_return_basis: Literal["nav_0_over_initial_wealth_1"]
    subwindow_first_return_basis: Literal["resolved_start_nav_over_prior_session_nav"]
    maximum_drawdown_basis: Literal["window_local_peak_from_normalized_wealth_1"]
    series_operation_order: Literal["slice_then_downsample"]
    read_path_mutation_policy: Literal["forbidden"]
    windows: tuple[ResultEvaluationWindowSeed, ...]
    primary_metrics: tuple[str, ...]
    full_history_comparison_scopes: tuple[Literal["strategy_absolute", "relative"], ...]
    export_contract: Literal["immutable_result_evaluation_bundle"]
    series_identity_fields: tuple[str, ...]

    @model_validator(mode="after")
    def validate_policy(self) -> ResultEvaluationPolicySeed:
        expected_windows = (
            ("full_history", None),
            ("trailing_10_years", 10),
            ("trailing_4_years", 4),
            ("trailing_1_year", 1),
        )
        actual = tuple(
            (item.window_key, item.trailing_calendar_years)
            for item in sorted(self.windows, key=lambda value: value.ordinal)
            if item.public
        )
        if actual != expected_windows or tuple(item.ordinal for item in self.windows) != (
            0,
            1,
            2,
            3,
        ):
            raise ValueError("Result evaluation windows must be full/10y/4y/1y")
        if set(self.primary_metrics) != {
            "strategy.cagr",
            "benchmark.cagr",
            "relative.cagr_spread",
            "strategy.sharpe_ratio",
            "strategy.maximum_drawdown",
        }:
            raise ValueError("Result evaluation primary metrics are incomplete")
        if set(self.series_identity_fields) != {
            "evaluation_id",
            "evaluation_fingerprint",
            "methodology_key",
            "window_key",
            "requested_start",
            "requested_end",
            "resolved_start",
            "resolved_end",
        }:
            raise ValueError("Result evaluation series identity is incomplete")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


class StrategyFormalPopulationPolicySeed(StrictModel):
    minimum_eligible_count: int = Field(ge=1)
    minimum_eligible_multiple_of_target_k: int = Field(ge=1)
    maximum_target_fraction_of_rankable: float = Field(gt=0.0, le=1.0)
    minimum_rankable_fraction_of_eligible: float = Field(ge=0.0, le=1.0)


class StrategyExecutionPolicySeed(StrictModel):
    long_only: Literal[True]
    weighting: Literal[
        "equal_selected_assets",
        "equal_selected_assets_with_boundary_tie_sharing",
    ]
    missing_decision: Literal["fail"]
    selection_buffer: Literal["half_k"] | None = None
    formal_population: StrategyFormalPopulationPolicySeed


class ResearchStrategySeed(StrictModel):
    family_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    variant_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str = Field(min_length=1, max_length=240)
    applicable_instrument_families: tuple[str, ...] = Field(min_length=1)
    selection_semantics: dict[str, object]
    research_hypothesis: str = Field(min_length=1)
    parameters: dict[str, object]
    version_number: Literal[1]
    implementation_key: str = Field(min_length=1, max_length=240)
    input_dataset_field_ref: DatasetFieldRefSeed
    output_dataset_field_ref: DatasetFieldRefSeed
    decision_schedule_keys: tuple[Literal["weekly", "monthly"], ...] = Field(min_length=1)
    execution_policy: StrategyExecutionPolicySeed

    @model_validator(mode="after")
    def validate_instrument_families(self) -> ResearchStrategySeed:
        if self.applicable_instrument_families != tuple(
            sorted(set(self.applicable_instrument_families))
        ):
            raise ValueError("Strategy instrument families must be canonical")
        if any(
            re.fullmatch(r"[a-z][a-z0-9_]{1,63}", value) is None
            for value in self.applicable_instrument_families
        ):
            raise ValueError("Strategy instrument family key is invalid")
        return self


def required_strategy_population(
    definition: ResearchStrategySeed,
    *,
    target_k: int,
    formal: bool,
) -> int:
    """Resolve Strategy breadth from its contract, never from its name."""

    if not formal:
        return target_k
    policy = definition.execution_policy.formal_population
    return max(
        policy.minimum_eligible_count,
        policy.minimum_eligible_multiple_of_target_k * target_k,
    )


class ResearchDefenseTimingPolicySeed(StrictModel):
    family_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    variant_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str = Field(min_length=1, max_length=240)
    formula_identity: str = Field(min_length=1)
    research_hypothesis: str = Field(min_length=1)
    version_number: Literal[1]
    implementation_key: str = Field(min_length=1, max_length=240)
    research_status: Literal["exploratory", "formal"]
    evaluation_schedule_key: Literal["weekly", "monthly"]
    compatible_strategy_schedule_keys: tuple[Literal["weekly", "monthly"], ...] = Field(
        min_length=1
    )
    input_dataset_field_ref: DatasetFieldRefSeed
    input_policy: DefenseTimingInputPolicySeed
    rule: DefenseTimingRuleSeed


class ResearchMethodRegistry(StrictModel):
    framework_runtime: FrameworkResearchPolicy | FactorOwnedResearchPolicy | None = None
    schema_version: Literal[
        "v0.24.research_methods.v8",
        "v0.25.research_methods.v1",
        "v0.26.research_methods.v1",
        "v0.30.research_methods.v1",
    ]
    contract_kind: Literal["research_methods"]
    contract_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    decision_schedules: tuple[DecisionScheduleSeed, ...] = Field(min_length=2)
    market_execution_environments: tuple[MarketExecutionEnvironmentSeed, ...] = Field(min_length=1)
    experiment_window_policy: ExperimentWindowPolicySeed
    signal_policy: SignalPolicySeed
    fold_policies: tuple[FoldPolicySeed, ...] = Field(min_length=1)
    run_pipeline: ResearchRunPipelineSeed
    experiment_retention: ExperimentRetentionSeed
    runtime_identity_policy: ResearchRuntimeIdentityPolicySeed
    targets: tuple[SharedTargetSeed, ...]
    model_parameter_presets: tuple[OwnedPresetSeed, ...] = ()
    training_presets: tuple[OwnedPresetSeed, ...]
    models: tuple[ModelDefinitionSeed, ...] = Field(min_length=1)
    strategies: tuple[ResearchStrategySeed, ...] = Field(min_length=1)
    strategy_presets: tuple[StrategyParameterPresetSeed, ...]
    backtest_policy: BacktestPolicySeed
    result_evaluation: ResultEvaluationPolicySeed
    defense_timing_policies: tuple[ResearchDefenseTimingPolicySeed, ...]
    defense_allocation_policies: tuple[DefenseAllocationPolicySeed, ...]
    defenses: tuple[DefenseSeed, ...]
    market_timing_methods: tuple[MarketTimingMethodSeed, ...] = ()

    @model_validator(mode="after")
    def validate_registry(self) -> ResearchMethodRegistry:
        _unique("Market timing method", [item.method_key for item in self.market_timing_methods])
        if self.market_timing_methods and self.schema_version not in {
            "v0.25.research_methods.v1",
            "v0.26.research_methods.v1",
            "v0.30.research_methods.v1",
        }:
            raise ValueError("Market timing requires the new Research Method schema")
        _unique("Decision Schedule", [item.schedule_key for item in self.decision_schedules])
        expected_schedules = (
            {"daily", "weekly", "monthly"} if self.framework_runtime else {"weekly", "monthly"}
        )
        if {item.schedule_key for item in self.decision_schedules} != expected_schedules:
            raise ValueError("Research Methods must publish weekly and monthly schedules")
        _unique(
            "Market Execution Environment",
            [item.environment_key for item in self.market_execution_environments],
        )
        expected_environments = {
            "us_sp500_stock_v1",
            "us_etf_v1",
            "cn_domestic_equity_etf_v1",
        }
        if {item.environment_key for item in self.market_execution_environments} != (
            expected_environments
        ):
            raise ValueError("Research Methods must publish exactly three experiment environments")
        _unique("Target", [item.target_key for item in self.targets])
        _unique("Fold Policy", [item.fold_policy_key for item in self.fold_policies])
        _unique("Model", [item.family_key for item in self.models])
        _unique(
            "Model parameter preset",
            [(item.model_key, item.preset_key) for item in self.model_parameter_presets],
        )
        _unique(
            "Training preset",
            [(item.model_key, item.preset_key) for item in self.training_presets],
        )
        _unique("Strategy", [item.variant_key for item in self.strategies])
        _unique(
            "Strategy preset",
            [(item.strategy_variant_key, item.preset_key) for item in self.strategy_presets],
        )
        _unique(
            "Defense Timing Policy",
            [(item.variant_key, item.version_number) for item in self.defense_timing_policies],
        )
        _unique(
            "Defense Allocation Policy",
            [(item.variant_key, item.version_number) for item in self.defense_allocation_policies],
        )
        _unique(
            "Defense",
            [(item.variant_key, item.version_number) for item in self.defenses],
        )
        model_keys = {item.family_key for item in self.models}
        target_keys = {item.target_key for item in self.targets}
        model_presets = {(item.model_key, item.preset_key) for item in self.model_parameter_presets}
        training_presets = {(item.model_key, item.preset_key) for item in self.training_presets}
        fold_policies: dict[str, FoldPolicySeed] = {
            item.fold_policy_key: item for item in self.fold_policies
        }
        for model in self.models:
            if not set(model.target_keys) <= target_keys:
                raise ValueError(f"Model references an unknown Target: {model.family_key}")
            if any(
                (model.family_key, key) not in model_presets for key in model.parameter_preset_keys
            ):
                raise ValueError(
                    f"Model references an unknown parameter preset: {model.family_key}"
                )
            if any(
                (model.family_key, key) not in training_presets
                for key in model.training_preset_keys
            ):
                raise ValueError(f"Model references an unknown training preset: {model.family_key}")
            _forbid_decision_frequency(model.model_dump(mode="json"), model.family_key)
        referenced_models = {
            item.model_key for item in (*self.model_parameter_presets, *self.training_presets)
        }
        if not referenced_models <= model_keys:
            raise ValueError("A preset references an unknown Model")
        referenced_parameter_presets = {
            (model.family_key, preset_key)
            for model in self.models
            for preset_key in model.parameter_preset_keys
        }
        referenced_training_presets = {
            (model.family_key, preset_key)
            for model in self.models
            for preset_key in model.training_preset_keys
        }
        referenced_targets = {
            target_key for model in self.models for target_key in model.target_keys
        }
        if referenced_parameter_presets != model_presets:
            raise ValueError("Research Methods contain an unreferenced parameter preset")
        if referenced_training_presets != training_presets:
            raise ValueError("Research Methods contain an unreferenced training preset")
        if referenced_targets != target_keys:
            raise ValueError("Research Methods contain an unreferenced Target")
        for item in (*self.targets, *self.model_parameter_presets, *self.training_presets):
            _forbid_decision_frequency(item.model_dump(mode="json"), "model axis")
        for preset in self.training_presets:
            key = preset.semantics.get("fold_policy_key")
            fold_policy = fold_policies.get(str(key))
            if fold_policy is None:
                raise ValueError(f"Training preset references an unknown Fold Policy: {key}")
            for field in (
                "observation_grid",
                "fold_mode",
                "minimum_train_groups",
                "validation_groups",
                "prediction_groups",
                "embargo_groups",
                "random_split",
            ):
                if preset.semantics.get(field) != getattr(fold_policy, field):
                    raise ValueError(f"Training preset differs from Fold Policy {key}: {field}")
        schedule_keys = {item.schedule_key for item in self.decision_schedules}
        strategy_keys = {item.variant_key for item in self.strategies}
        if {item.strategy_variant_key for item in self.strategy_presets} - strategy_keys:
            raise ValueError("A Strategy preset references an unknown Strategy")
        for strategy in self.strategies:
            if not set(strategy.decision_schedule_keys) <= schedule_keys:
                raise ValueError("Strategy references an unknown Decision Schedule")
            if strategy.selection_semantics.get("tie_break") != "security_sid":
                raise ValueError("Strategy rank ties must break on immutable security_sid")
        for timing_policy in self.defense_timing_policies:
            if (
                timing_policy.evaluation_schedule_key not in schedule_keys
                or not set(timing_policy.compatible_strategy_schedule_keys) <= schedule_keys
            ):
                raise ValueError("Defense Timing references an unknown Decision Schedule")
        timing_keys = {
            (item.variant_key, item.version_number) for item in self.defense_timing_policies
        }
        allocation_keys = {
            (item.variant_key, item.version_number) for item in self.defense_allocation_policies
        }
        referenced_timing: set[tuple[str, int]] = set()
        referenced_allocation: set[tuple[str, int]] = set()
        for defense in self.defenses:
            if (
                defense.applicable_market_keys != ("US",)
                or defense.applicable_instrument_families != ("stock",)
                or defense.required_universe_keys
                != (
                    "sp500_current_production",
                    "sp500_historical_free_research",
                )
            ):
                raise ValueError(
                    "RSP/SPY Defense must be scoped to the S&P 500 research "
                    "and production universes"
                )
            if defense.timing_policy_ref is not None:
                key = (
                    defense.timing_policy_ref.variant_key,
                    defense.timing_policy_ref.version_number,
                )
                if key not in timing_keys:
                    raise ValueError("Defense references an unknown Timing Policy")
                referenced_timing.add(key)
            if defense.defensive_allocation_policy_ref is not None:
                key = (
                    defense.defensive_allocation_policy_ref.variant_key,
                    defense.defensive_allocation_policy_ref.version_number,
                )
                if key not in allocation_keys:
                    raise ValueError("Defense references an unknown Allocation Policy")
                referenced_allocation.add(key)
        if referenced_timing != timing_keys or referenced_allocation != allocation_keys:
            raise ValueError("Research Methods contain an unreferenced Defense Policy")
        _forbid_retired_identity(self.model_dump(mode="json"))
        return self

    def model(self, family_key: str) -> ModelDefinitionSeed:
        return _required_by_key(self.models, "family_key", family_key, "Model")

    def market_environment(self, environment_key: str) -> MarketExecutionEnvironmentSeed:
        return _required_by_key(
            self.market_execution_environments,
            "environment_key",
            environment_key,
            "Market Execution Environment",
        )

    def defense(self, variant_key: str) -> DefenseSeed:
        return _required_by_key(self.defenses, "variant_key", variant_key, "Defense")

    def defense_timing(self, defense_variant_key: str) -> ResearchDefenseTimingPolicySeed:
        reference = self.defense(defense_variant_key).timing_policy_ref
        if reference is None:
            raise ValueError(f"Defense has no Timing Policy: {defense_variant_key}")
        matches = tuple(
            item
            for item in self.defense_timing_policies
            if item.variant_key == reference.variant_key
            and item.version_number == reference.version_number
        )
        if len(matches) != 1:
            raise ValueError(f"Unknown Defense Timing Policy: {defense_variant_key}")
        return matches[0]

    def defense_source_factor_definition_id(self, defense_variant_key: str) -> str:
        rule = self.defense_timing(defense_variant_key).rule
        if not isinstance(rule, RspSpy63RelativeStrengthExposureRuleSeed):
            raise ValueError(f"Defense Timing Policy has no source Factor: {defense_variant_key}")
        return rule.source_factor_definition_id

    def defense_allocation(self, defense_variant_key: str) -> DefenseAllocationPolicySeed:
        reference = self.defense(defense_variant_key).defensive_allocation_policy_ref
        if reference is None:
            raise ValueError(f"Defense has no Allocation Policy: {defense_variant_key}")
        matches = tuple(
            item
            for item in self.defense_allocation_policies
            if item.variant_key == reference.variant_key
            and item.version_number == reference.version_number
        )
        if len(matches) != 1:
            raise ValueError(f"Unknown Defense Allocation Policy: {defense_variant_key}")
        return matches[0]

    def training_preset(self, model_key: str, preset_key: str) -> OwnedPresetSeed:
        matches = tuple(
            item
            for item in self.training_presets
            if item.model_key == model_key and item.preset_key == preset_key
        )
        if len(matches) != 1:
            raise ValueError(f"Unknown Training Preset: {model_key}:{preset_key}")
        return matches[0]

    def validate_dependencies(
        self,
        *,
        data_contracts: Mapping[str, object],
        assets: Mapping[str, object],
        factors: Mapping[str, object],
    ) -> None:
        """Close every v0.24 cross-component reference without compatibility aliases."""

        datasets = {str(item["key"]): item for item in _mapping_items(data_contracts, "datasets")}
        dataset_fields = {
            key: {str(field["name"]) for field in _mapping_items(value, "fields")}
            for key, value in datasets.items()
        }
        field_refs = [
            *(item.input_dataset_field_ref for item in self.market_timing_methods),
            *(item.output_dataset_field_ref for item in self.market_timing_methods),
            *(item.price_field_ref for item in self.targets),
            self.signal_policy.input_dataset_field_ref,
            self.signal_policy.context_input_dataset_field_ref,
            self.signal_policy.output_dataset_field_ref,
            *(item.input_dataset_field_ref for item in self.models),
            *(item.output_dataset_field_ref for item in self.models),
            *(item.input_dataset_field_ref for item in self.strategies),
            *(item.output_dataset_field_ref for item in self.strategies),
            self.backtest_policy.strategy_target_field_ref,
            self.backtest_policy.execution_price_field_ref,
            self.backtest_policy.valuation_price_field_ref,
            *self.backtest_policy.output_dataset_field_refs,
            self.backtest_policy.benchmark.price_field_ref,
            *self.result_evaluation.input_dataset_field_refs,
            *(item.input_dataset_field_ref for item in self.defense_timing_policies),
            *(
                item.reserve_balance.accrual_policy.rate_field_ref
                for item in self.defense_allocation_policies
            ),
            *(
                item.reserve_balance.accrual_policy.availability_field_ref
                for item in self.defense_allocation_policies
            ),
        ]
        for reference in field_refs:
            fields = dataset_fields.get(reference.dataset_key)
            if fields is None or reference.field_name not in fields:
                raise ValueError(
                    "Research Method references an unknown v0.24 Dataset field: "
                    f"{reference.dataset_key}.{reference.field_name}"
                )

        if assets.get("contract_kind") != "assets":
            raise ValueError("Research Methods require the v0.24 Asset Contracts")
        inventory_policy = assets.get("inventory_policy")
        if (
            not isinstance(inventory_policy, Mapping)
            or inventory_policy.get("record_authority") != "activated_database_revisions"
        ):
            raise ValueError("Research Methods require database-authoritative Asset Contracts")
        entity_keys = {str(item["key"]) for item in _mapping_items(assets, "entities")}
        required_asset_entities = {
            "security",
            "research_asset_state_interval",
            "quality_gate_assessment",
            "asset_pool_release",
        }
        if not required_asset_entities <= entity_keys:
            raise ValueError(
                "Asset Contracts omit a downstream-required entity: "
                f"{sorted(required_asset_entities - entity_keys)}"
            )

        if factors.get("contract_kind") != "factors":
            raise ValueError("Research Methods require the v0.24 Factor Contracts")
        materialization = factors.get("materialization_contract")
        if not isinstance(materialization, Mapping):
            raise ValueError("Factor Contracts omit their materialization contract")
        outputs = materialization.get("output_datasets_by_axis")
        if not isinstance(outputs, Mapping) or outputs.get("security_panel") != (
            self.signal_policy.input_dataset_field_ref.dataset_key
        ):
            raise ValueError("Signal Policy input must be the Factor security-panel output")
        if outputs.get("cross_section_context") != (
            self.signal_policy.context_input_dataset_field_ref.dataset_key
        ) or outputs.get("reference_series") != (
            self.signal_policy.context_input_dataset_field_ref.dataset_key
        ):
            raise ValueError("Signal Policy context input must be the Factor context output")
        operator_keys = {
            str(item["operator_key"]) for item in _mapping_items(factors, "operator_registry")
        }
        if not set(self.signal_policy.operator_keys_by_transform.values()) <= operator_keys:
            raise ValueError("Signal Policy references an unknown Factor operator")

        series = {str(item["key"]) for item in _mapping_items(data_contracts, "series")}
        reserve_series = {
            item.reserve_balance.accrual_policy.series_key
            for item in self.defense_allocation_policies
        }
        if not reserve_series <= series:
            raise ValueError(
                "Reserve balance references an unknown rate series: "
                f"{sorted(reserve_series - series)}"
            )


def load_research_method_registry(
    path: Path,
    *,
    data_contracts_path: Path | None = None,
    assets_path: Path | None = None,
    factors_path: Path | None = None,
) -> ResearchMethodRegistry:
    try:
        registry = ResearchMethodRegistry.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValueError(f"Research Method Registry does not exist: {path}") from error
    release_root = path.resolve().parents[1]
    resolved_data_contracts = data_contracts_path or (
        release_root / "catalogs" / f"data_contracts.v{registry.contract_version}.json"
    )
    resolved_assets = assets_path or (
        release_root / "registries" / f"assets.v{registry.contract_version}.json"
    )
    resolved_factors = factors_path or (
        release_root / "registries" / f"factors.v{registry.contract_version}.json"
    )
    try:
        data_contracts = json.loads(resolved_data_contracts.read_text(encoding="utf-8"))
        assets = json.loads(resolved_assets.read_text(encoding="utf-8"))
        factors = json.loads(resolved_factors.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValueError(
            "Research Methods require the v0.24 Data, Asset, and Factor Contracts"
        ) from error
    registry.validate_dependencies(
        data_contracts=data_contracts,
        assets=assets,
        factors=factors,
    )
    return registry


@lru_cache(maxsize=1)
def current_research_method_registry() -> ResearchMethodRegistry:
    return load_research_method_registry(
        runtime_contract_release().component_path("research_methods")
    )


def _required_by_key[T](values: tuple[T, ...], attribute: str, key: str, label: str) -> T:
    matches = tuple(item for item in values if getattr(item, attribute) == key)
    if len(matches) != 1:
        raise ValueError(f"Unknown {label}: {key}")
    return matches[0]


def _mapping_items(document: Mapping[str, object], key: str) -> tuple[Mapping[str, object], ...]:
    value = document.get(key)
    if not isinstance(value, list) or not all(isinstance(item, Mapping) for item in value):
        raise ValueError(f"v0.24 dependency document has an invalid {key} collection")
    return tuple(value)


def _forbid_decision_frequency(value: object, label: str) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if str(key) in {"frequency", "frequencies", "decision_schedule_keys"}:
                raise ValueError(f"{label} cannot own a Decision Schedule axis")
            _forbid_decision_frequency(item, label)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _forbid_decision_frequency(item, label)
    elif value in {"weekly", "monthly"}:
        raise ValueError(f"{label} cannot contain a Decision frequency")


def _forbid_retired_identity(value: object) -> None:
    if isinstance(value, Mapping):
        for item in value.values():
            _forbid_retired_identity(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _forbid_retired_identity(item)
    elif isinstance(value, str):
        lowered = value.lower()
        forbidden = (
            "style_rotation.v022",
            "style_rotation.v023",
            "_parity",
            "legacy_",
            "compat_runtime",
        )
        if any(token in lowered for token in forbidden):
            raise ValueError(f"Research Methods contain a retired identity: {value}")


def _unique(label: str, values: list[object]) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"Duplicate {label} identity")
