"""Typed v0.25 policies embedded in the five canonical contract components."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import model_validator

from style_rotation.core.contract_types import StrictModel


class FrameworkInputPolicy(StrictModel):
    roles: Literal["investment_execution_and_explicit_signal_sources_are_independent"]
    selection: Literal["each_enabled_branch_requires_explicit_source_selection_no_default"]
    storage: Literal["reuse_canonical_security_dataset_revisions_without_copying_by_role"]
    lineage: Literal["each_role_pins_own_pool_binding_quality_dataset_calendar_and_availability"]
    availability: Literal["source_available_at_not_after_investment_decision_cutoff"]
    alignment: Literal["explicit_identity_mapping_or_portfolio_scalar_no_implicit_broadcast"]
    factor_binding: Literal["formula_identity_separate_from_request_source_subject_binding"]
    source_scope: Literal[
        "ohlcv_only_in_current_framework_non_ohlcv_and_multi_input_factors_deferred"
    ]
    quality: Literal["each_source_requires_its_own_passed_profile_no_investment_pool_substitution"]


class FrameworkResearchPolicy(StrictModel):
    selection_schema: dict[str, Any]
    configuration_authority: Literal[
        "framework_selection_schema_is_the_only_active_strategy_configuration"
    ]
    legacy_catalog_usage: Literal[
        "old_strategy_presets_and_defenses_are_historical_readers_not_new_framework_admission_rules"
    ]
    frequencies: Literal[
        "independent_daily_weekly_monthly_cartesian_product_then_both_cost_profiles"
    ]
    selection: Literal[
        "manual_positive_k_and_optional_absolute_buffer_rank_at_least_k_boundary_tie_sharing"
    ]
    buffer_basis: Literal["previous_cross_sectional_selection_unaffected_by_timing_exposure"]
    composition: Literal["latest_base_target_times_exposure_apply_both_then_net_once"]
    timing_only: Literal["equal_weight_eligible_investment_assets_on_timing_decision"]
    timing_history: Literal["daily_reference_strictly_before_current_branch_updates_only_when_due"]
    execution: Literal[
        "next_legal_investment_open_self_financing_preserve_frozen_holdings_scale_available_budget"
    ]
    population: Literal["small_pool_k_and_score_coverage_are_disclosures_not_promotion_barriers"]
    admission: Literal[
        "valid_inputs_causal_signals_execution_identity_and_complete_cost_cohort_required"
    ]
    result_presentation: Literal[
        "cagr_sharpe_full_metrics_windows_charts_trades_holdings_and_evidence"
    ]
    task_lifecycle: Literal[
        "shared_scheduler_immutable_submission_cancel_retry_isolation_and_explicit_restart_expiry"
    ]
    window: Literal["backend_resolved_common_ready_window_auto_fill_with_upstream_validation"]

    @model_validator(mode="after")
    def validate_schema(self) -> FrameworkResearchPolicy:
        from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection

        if self.selection_schema != FrameworkExperimentSelection.model_json_schema():
            raise ValueError("framework_selection_schema_differs_from_runtime_type")
        return self


class FactorOwnedInputPolicy(StrictModel):
    selection: Literal["factor_selection_without_user_source_configuration"]
    dependencies: Literal["server_resolves_named_inputs_from_factor_registry"]
    storage: Literal["reuse_canonical_security_dataset_revisions_without_copying_by_role"]
    lineage: Literal["each_input_pins_subject_quality_dataset_revision_calendar_and_availability"]
    availability: Literal["native_calendar_then_available_at_investment_decision_cutoff"]
    alignment: Literal["market_series_for_timing_or_explicit_model_broadcast"]
    source_scope: Literal["asset_and_market_technical_with_historical_macro_readers"]
    quality: Literal["each_input_requires_passed_profile_no_synthetic_missing_values"]


class FactorOwnedResearchPolicy(FrameworkResearchPolicy):
    @model_validator(mode="after")
    def validate_schema(self) -> FactorOwnedResearchPolicy:
        from style_rotation.catalog.factor_selection import FactorExperimentSelection

        if self.selection_schema != FactorExperimentSelection.model_json_schema():
            raise ValueError("framework_selection_schema_differs_from_runtime_type")
        return self
