from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from style_rotation.catalog.research_methods import (
    load_research_method_registry,
    required_strategy_population,
)
from style_rotation.config.result_evaluation import current_result_evaluation_policy

ROOT = Path(__file__).resolve().parents[2]
METHODS = ROOT / "v0.24" / "registries" / "research_methods.v0.24.0.json"
DATA_CONTRACTS = ROOT / "v0.24" / "catalogs" / "data_contracts.v0.24.0.json"
ASSETS = ROOT / "v0.24" / "registries" / "assets.v0.24.0.json"
FACTORS = ROOT / "v0.24" / "registries" / "factors.v0.24.0.json"


def test_v024_research_methods_are_one_versioned_dependency_closed_contract() -> None:
    registry = load_research_method_registry(METHODS)

    assert registry.contract_kind == "research_methods"
    assert registry.contract_version == "0.24.0"
    assert not (METHODS.parent / "research_methods.json").exists()
    assert len(registry.models) == 8
    assert len(registry.strategies) == 2
    assert len(registry.defenses) == 1


def test_strategy_population_rules_are_explicit_and_name_independent() -> None:
    registry = load_research_method_registry(METHODS)
    by_key = {item.variant_key: item for item in registry.strategies}
    etf = by_key["cross_section_rank_top_k_etf"]
    stock = by_key["cross_section_rank_top_k_large_cap"]

    assert required_strategy_population(etf, target_k=1, formal=True) == 4
    assert required_strategy_population(etf, target_k=2, formal=True) == 4
    assert required_strategy_population(etf, target_k=3, formal=True) == 4
    assert etf.execution_policy.formal_population.maximum_target_fraction_of_rankable == 0.75
    assert etf.execution_policy.formal_population.minimum_rankable_fraction_of_eligible == 0.0
    assert required_strategy_population(stock, target_k=20, formal=True) == 100
    assert required_strategy_population(stock, target_k=20, formal=False) == 20
    renamed = etf.model_copy(update={"variant_key": "renamed_strategy"})
    assert required_strategy_population(renamed, target_k=3, formal=True) == 4

    runtime = (ROOT / "src/style_rotation/strategy/runtime.py").read_text(encoding="utf-8")
    compilation = (ROOT / "src/style_rotation/experiment/compilation.py").read_text(
        encoding="utf-8"
    )
    assert 'endswith("_etf")' not in runtime + compilation
    assert not (ROOT / "src/style_rotation/strategy/cross_section_topk.py").exists()


def test_model_identity_is_daily_and_shared_by_weekly_and_monthly_schedules() -> None:
    registry = load_research_method_registry(METHODS)
    document = json.loads(METHODS.read_text(encoding="utf-8"))

    assert {item.schedule_key for item in registry.decision_schedules} == {
        "weekly",
        "monthly",
    }
    assert {item.observation_grid for item in registry.decision_schedules} == {
        "market_environment_completed_session_daily"
    }
    for section in ("targets", "model_parameter_presets", "training_presets", "models"):
        serialized = json.dumps(document[section], sort_keys=True)
        assert '"frequency"' not in serialized
        assert '"decision_schedule_keys"' not in serialized
        assert '"weekly"' not in serialized
        assert '"monthly"' not in serialized
    assert {tuple(item.decision_schedule_keys) for item in registry.strategies} == {
        ("weekly", "monthly")
    }
    assert registry.run_pipeline.frequency_independent_stages[-1] == ("train_and_score_daily_model")
    assert registry.run_pipeline.frequency_dependent_stages[0] == ("sample_decision_schedule")
    assert registry.run_pipeline.model_reuse == (
        "fit_and_score_once_per_exact_training_context_across_schedules"
    )


def test_research_methods_publish_three_compact_experiment_environments() -> None:
    environments = load_research_method_registry(METHODS).market_execution_environments

    assert {item.environment_key for item in environments} == {
        "us_sp500_stock_v1",
        "us_etf_v1",
        "cn_domestic_equity_etf_v1",
    }
    by_key = {item.environment_key: item for item in environments}
    assert not hasattr(by_key["us_sp500_stock_v1"], "required_universe_keys")
    assert by_key["us_etf_v1"].applicable_instrument_families == ("etf",)
    assert by_key["us_etf_v1"].benchmark_policy_key == "spy_total_return"
    assert by_key["cn_domestic_equity_etf_v1"].model_dump(mode="json") == {
        "environment_key": "cn_domestic_equity_etf_v1",
        "market_key": "CN",
        "applicable_instrument_families": ["etf"],
        "supported_currencies": ["CNY"],
        "supported_calendar_keys": ["XSHE", "XSHG"],
        "calendar_dataset_role": "calendar",
        "valuation_dataset_role": "valuation_market",
        "benchmark_dataset_role": "benchmark_market",
        "benchmark_subject_security_key": "cn:xshg:510300",
        "benchmark_policy_key": "csi300_total_return_510300",
        "uninvested_cash_policy_key": "constant_nav_one_v1",
        "backtest_policy_key": "daily_self_financing_total_return_v1",
        "settlement_policy_key": "cn_etf_security_t_plus_one_v1",
        "execution_constraint_policy_key": (
            "cn_etf_daily_suspension_and_directional_price_limit_v1"
        ),
        "cost_profile_keys": ["standard_10bps_per_side", "stress_20bps_per_side"],
        "runtime_status": "active",
        "implementation_key": "style_rotation.experiment.market.cn_domestic_equity_etf_v1",
    }


def test_window_policy_uses_a_quality_floor_not_a_fixed_member_count() -> None:
    registry = load_research_method_registry(METHODS)
    policy = registry.experiment_window_policy
    floor = policy.quality_floor

    assert policy.request_mode == "backend_generated_opaque_choice"
    assert policy.free_form_start_date == "forbidden"
    assert policy.asset_selection_modes == ("all_pool", "subset")
    assert policy.default_choice_rule == "earliest_complete"
    assert policy.invalid_or_stale_choice == "reject_without_silent_date_shift"
    assert policy.dataset_coverage_rule == (
        "factor_roles_cover_input_history_result_roles_cover_requested_window"
    )
    assert policy.result_comparison_start_rule == (
        "requested_start_cash_strategy_and_benchmark_normalized_to_one"
    )
    assert policy.readiness_owner == (
        "experiment_runtime_after_exact_asset_factor_model_and_strategy_selection"
    )
    assert "market_data_coverage_and_continuity" in policy.asset_fact_inputs
    assert set(policy.asset_layer_forbidden_inputs) == {
        "fixed_factor_warmup",
        "fixed_model_readiness",
        "fixed_strategy_breadth",
        "fixed_requested_start",
    }
    assert floor.required_asset_gate_status == "passed"
    assert floor.maximum_blocker_count == 0
    assert floor.fixed_member_count is False
    assert floor.membership_change_evidence == (
        "confirmed_or_disclosed_evidence_backed_reconstruction"
    )
    assert floor.result_grade_without_proven_pit == "research_grade_reconstructed"
    assert floor.pit_claim_policy == "never_infer_from_coverage_or_member_count"
    assert floor.historical_membership_population_floor_ratio == "0.580000000000000000"
    assert floor.minimum_factor_coverage_ratio == "0.900000000000000000"
    assert floor.dynamic_pool_algorithm_key == "dynamic_time_local_pool_v1"
    assert floor.strict_subset_algorithm_key == "strict_fixed_subset_v1"
    assert floor.dynamic_pool_quality_rule == (
        "factor_coverage_through_model_readiness_and_each_decision_member_coverage_from_start"
    )
    assert floor.subset_start_rule == (
        "every_selected_security_complete_through_factor_and_model_warmup"
    )
    assert floor.subset_post_start_rule == (
        "fixed_whitelist_intersect_time_local_membership_without_unselected_replacement"
    )


def test_signal_and_fold_policies_close_previously_implicit_references() -> None:
    registry = load_research_method_registry(METHODS)

    assert set(registry.signal_policy.allowed_transform_keys) == {
        "cs_rank",
        "cs_zscore",
        "signed_view",
        "threshold_state",
        "cross_event",
    }
    assert registry.signal_policy.input_dataset_field_ref.dataset_key == ("factor_value_daily")
    assert registry.signal_policy.context_input_dataset_field_ref.dataset_key == (
        "factor_context_value_daily"
    )
    assert set(registry.signal_policy.operator_keys_by_transform.values()) == {
        "CSRank",
        "CSZScore",
        "SignedView",
        "ThresholdState",
        "CrossEvent",
    }
    assert {item.fold_policy_key for item in registry.fold_policies} == {
        "daily_expanding_126_21_21_v1"
    }
    assert {item.semantics["fold_policy_key"] for item in registry.training_presets} == {
        "daily_expanding_126_21_21_v1"
    }
    identity = registry.runtime_identity_policy
    assert "frequency" in identity.training_context_forbidden_fields
    assert "frequency" not in identity.training_context_identity_fields
    assert "frequency" in identity.decision_schedule_identity_fields


def test_sp500_candidate_model_presets_are_explicit_frontend_options() -> None:
    registry = load_research_method_registry(METHODS)
    presets = {
        (item.model_key, item.preset_key): item.semantics
        for item in registry.training_presets
    }

    ridge = presets[
        ("ridge_cross_sectional_regression", "expanding_daily_ridge_alpha10_v1")
    ]
    assert ridge["hyperparameters"] == {"alpha": "10"}

    for trees in (50, 100):
        shallow = presets[
            (
                "lightgbm_cross_sectional_regression",
                f"expanding_daily_lightgbm_shallow_{trees}_v1",
            )
        ]
        assert shallow["hyperparameters"] == {
            "n_estimators": trees,
            "learning_rate": "0.05",
            "num_leaves": 4,
            "max_depth": 2,
            "min_child_samples": 100,
            "subsample": "1.0",
            "colsample_bytree": "1.0",
            "reg_alpha": "0",
            "reg_lambda": "1",
        }
        assert shallow["seed"] == 20260827


def test_backtest_cost_benchmark_and_pending_order_semantics_are_unambiguous() -> None:
    registry = load_research_method_registry(METHODS)
    policy = registry.backtest_policy
    raw = METHODS.read_text(encoding="utf-8")

    assert policy.benchmark.resolution_rule == "from_resolved_market_execution_environment"
    assert policy.benchmark.primary_series_cost_policy == "frictionless"
    assert policy.benchmark.initialization == "normalize_to_one_at_requested_start"
    assert policy.result_path_initialization == (
        "emit_requested_start_cash_baseline_at_wealth_one_before_first_execution"
    )
    assert policy.primary_cost_profile_key == "standard_10bps_per_side"
    assert {item.profile_key: item.basis_points_per_side for item in policy.cost_profiles} == {
        "standard_10bps_per_side": 10,
        "stress_20bps_per_side": 20,
    }
    assert all(
        item.round_trip_interpretation == "two_sides_no_additional_multiplier"
        for item in policy.cost_profiles
    )
    assert policy.pending_target_expiry_rule == (
        "next_strategy_target_supersedes_every_unfilled_order_from_the_prior_target"
    )
    assert policy.daily_bar_fill_rule == (
        "all_or_nothing_at_open_adj_when_direction_is_tradable_else_zero_fill"
    )
    assert policy.blocked_order_capital_rule == (
        "blocked_positions_have_priority_leave_unavailable_buy_budget_in_cash_never_add_leverage"
    )
    assert '"pit_required"' not in raw
    assert '"security_sid": "4c9d81c0' not in raw
    assert '"security_sid": "6ec7ff5b' not in raw


def test_experiment_content_is_session_scoped_but_progress_is_backend_owned() -> None:
    registry = load_research_method_registry(METHODS)

    assert registry.experiment_retention.draft_retention == ("current_browser_session_only")
    assert registry.experiment_retention.result_retention == ("ephemeral_until_session_expiry")
    assert registry.experiment_retention.product_promotion == (
        "allowed_only_by_atomic_copy_into_product_owned_evidence"
    )
    assert registry.run_pipeline.progress_source == "backend_run_state"
    assert registry.run_pipeline.navigation_policy == (
        "frontend_navigation_must_not_delete_backend_run_state"
    )


def test_method_io_references_only_v024_dataset_fields() -> None:
    registry = load_research_method_registry(METHODS)

    deterministic = [item for item in registry.models if item.execution_mode == "deterministic"]
    supervised = [item for item in registry.models if item.execution_mode == "supervised"]
    assert {
        (item.input_dataset_field_ref.dataset_key, item.input_dataset_field_ref.field_name)
        for item in deterministic
    } == {("signal_value_daily", "value")}
    assert {
        (item.input_dataset_field_ref.dataset_key, item.input_dataset_field_ref.field_name)
        for item in supervised
    } == {("model_training_batch", "ordered_feature_values")}
    assert {
        (item.output_dataset_field_ref.dataset_key, item.output_dataset_field_ref.field_name)
        for item in registry.models
    } == {("model_score_daily", "score")}
    assert {
        (item.input_dataset_field_ref.dataset_key, item.input_dataset_field_ref.field_name)
        for item in registry.strategies
    } == {("model_score_daily", "score")}
    assert {
        (item.output_dataset_field_ref.dataset_key, item.output_dataset_field_ref.field_name)
        for item in registry.strategies
    } == {("strategy_target", "target_weight")}
    assert {
        (item.dataset_key, item.field_name)
        for item in registry.result_evaluation.input_dataset_field_refs
    } == {
        ("backtest_result", "session_date"),
        ("backtest_result", "net_nav"),
        ("backtest_result", "benchmark_nav"),
    }


def test_result_evaluation_is_loaded_from_the_unique_method_contract() -> None:
    policy = current_result_evaluation_policy()

    assert policy == load_research_method_registry(METHODS).result_evaluation
    assert tuple(item.window_key for item in policy.windows) == (
        "full_history",
        "trailing_10_years",
        "trailing_4_years",
        "trailing_1_year",
    )
    assert policy.annualization_trading_sessions == 252
    source = (ROOT / "src" / "style_rotation" / "config" / "result_evaluation.py").read_text(
        encoding="utf-8"
    )
    assert "result_interval_diagnostics.v0.23.0.json" not in source
    assert "product_recommendation_continuity.v0.23.0.json" not in source


def test_v024_registry_cannot_be_projected_into_retired_catalog_identities() -> None:
    source = (ROOT / "src" / "style_rotation" / "catalog" / "research_methods.py").read_text(
        encoding="utf-8"
    )

    assert "catalog_views" not in source
    assert "v022_aggregation" not in source
    assert "v022_strategy" not in source
    assert "v022_defense" not in source


def test_security_identity_price_and_reserve_semantics_are_canonical() -> None:
    registry = load_research_method_registry(METHODS)
    raw = METHODS.read_text(encoding="utf-8")
    policy = registry.defense_timing_policies[0]
    allocation = registry.defense_allocation_policies[0]

    assert {item.selection_semantics["tie_break"] for item in registry.strategies} == {
        "security_sid"
    }
    assert policy.rule.source_factor_definition_id == "context.RSP_SPY_REL_LOGRET_63"
    assert policy.rule.score_transform == "negative_of_factor_value"
    assert policy.input_dataset_field_ref.model_dump(mode="json") == {
        "dataset_key": "factor_context_value_daily",
        "field_name": "value",
    }
    assert registry.defenses[0].variant_key == "rsp_spy63_relative_strength_defense"
    assert registry.defenses[0].applicable_market_keys == ("US",)
    assert registry.defenses[0].applicable_instrument_families == ("stock",)
    assert registry.defenses[0].required_universe_keys == (
        "sp500_current_production",
        "sp500_historical_free_research",
    )
    assert not hasattr(registry.defenses[0], "supported_membership_modes")
    assert "p00" not in raw.lower()
    assert allocation.reserve_balance.balance_key == "usd_cash_reserve"
    assert allocation.reserve_balance.component_role == "reserve_balance"
    assert "synthetic_reserve" not in raw
    for retired in ("raw_open", "adjusted_close", "split_adjusted_close", "close_raw"):
        assert retired not in raw


def test_every_research_implementation_is_importable_without_rewrite() -> None:
    registry = load_research_method_registry(METHODS)
    keys = {
        *(item.implementation_key for item in registry.models),
        *(item.implementation_key for item in registry.strategies),
        *(item.implementation_key for item in registry.defense_timing_policies),
        *(item.implementation_key for item in registry.defense_allocation_policies),
        *(item.implementation_key for item in registry.defenses),
    }

    for key in keys:
        module_name, attribute = key.rsplit(".", 1)
        assert getattr(importlib.import_module(module_name), attribute)


def test_cross_component_closure_rejects_unknown_dataset_field(tmp_path: Path) -> None:
    methods = json.loads(METHODS.read_text(encoding="utf-8"))
    methods["models"][0]["input_dataset_field_ref"]["field_name"] = "missing_value"
    candidate = tmp_path / "methods.json"
    candidate.write_text(json.dumps(methods), encoding="utf-8")

    with pytest.raises(ValueError, match="unknown v0.24 Dataset field"):
        load_research_method_registry(
            candidate,
            data_contracts_path=DATA_CONTRACTS,
            assets_path=ASSETS,
            factors_path=FACTORS,
        )


def test_cross_component_closure_requires_database_authoritative_assets(
    tmp_path: Path,
) -> None:
    assets = json.loads(ASSETS.read_text(encoding="utf-8"))
    assets["inventory_policy"]["record_authority"] = "static_json"
    candidate = tmp_path / "assets.json"
    candidate.write_text(json.dumps(assets), encoding="utf-8")

    with pytest.raises(ValueError, match="database-authoritative Asset Contracts"):
        load_research_method_registry(
            METHODS,
            data_contracts_path=DATA_CONTRACTS,
            assets_path=candidate,
            factors_path=FACTORS,
        )


def test_cross_component_closure_rejects_unknown_factor_output(tmp_path: Path) -> None:
    factors = json.loads(FACTORS.read_text(encoding="utf-8"))
    factors["materialization_contract"]["output_datasets_by_axis"]["security_panel"] = (
        "factor_context_value_daily"
    )
    candidate = tmp_path / "factors.json"
    candidate.write_text(json.dumps(factors), encoding="utf-8")

    with pytest.raises(ValueError, match="Factor security-panel output"):
        load_research_method_registry(
            METHODS,
            data_contracts_path=DATA_CONTRACTS,
            assets_path=ASSETS,
            factors_path=candidate,
        )


def test_training_preset_cannot_reference_an_undefined_fold_policy(
    tmp_path: Path,
) -> None:
    methods = json.loads(METHODS.read_text(encoding="utf-8"))
    methods["training_presets"][0]["semantics"]["fold_policy_key"] = "missing"
    candidate = tmp_path / "methods.json"
    candidate.write_text(json.dumps(methods), encoding="utf-8")

    with pytest.raises(ValueError, match="unknown Fold Policy"):
        load_research_method_registry(
            candidate,
            data_contracts_path=DATA_CONTRACTS,
            assets_path=ASSETS,
            factors_path=FACTORS,
        )


def test_v023_generic_payload_contract_is_deleted_and_concrete_datasets_cover_io() -> None:
    assert not (ROOT / "v0.23" / "catalogs" / "payload_contracts.v0.23.0.json").exists()
    data_contracts = json.loads(DATA_CONTRACTS.read_text(encoding="utf-8"))
    datasets = {item["key"]: item for item in data_contracts["datasets"]}
    fields = {
        key: {item["name"]: item["data_type"] for item in value["fields"]}
        for key, value in datasets.items()
    }

    assert fields["factor_value_daily"]["value"] == "float64"
    assert fields["factor_value_daily"]["known_at"] == "timestamp_utc"
    assert fields["model_training_batch"]["ordered_feature_values"] == "float64_array"
    assert fields["model_training_batch"]["decision_cutoff_at"] == "timestamp_utc"
    assert fields["signal_value_daily"]["value"] == "float64"
    assert fields["signal_value_daily"]["known_at"] == "timestamp_utc"
    assert set(fields["backtest_result"]) >= {
        "gross_nav",
        "net_nav",
        "benchmark_nav",
        "buy_notional_fraction",
        "sell_notional_fraction",
        "gross_traded_fraction",
        "one_way_turnover",
        "transaction_cost_fraction",
    }
    assert "turnover" not in fields["backtest_result"]
    assert "cost" not in fields["backtest_result"]
