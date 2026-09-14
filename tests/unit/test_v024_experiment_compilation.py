from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import (
    AssetPoolAssetState,
    AssetPoolDatasetBinding,
    ResolvedAssetPool,
)
from style_rotation.experiment.compilation import (
    DraftAssetSelection,
    DraftModelSelection,
    DraftSignalSelection,
    DraftStrategySelection,
    ExperimentCompilationError,
    ExperimentCompiler,
    ExperimentDraftSelection,
)
from style_rotation.experiment.runtime import ExperimentPlan
from style_rotation.experiment.session import CompiledExperimentPlan
from style_rotation.signal.views import CrossSectionalRankStep, SignedViewStep


class _AssetPools:
    def __init__(
        self,
        pool: ResolvedAssetPool,
        sessions: pd.DataFrame,
        *,
        benchmark_start: date | None = None,
    ) -> None:
        self.pool = pool
        self.sessions = sessions
        self.benchmark_start = benchmark_start

    def resolve(
        self,
        *,
        profile: str,
        activation_channel: str,
        asset_pool_revision_id: uuid.UUID | None = None,
    ) -> ResolvedAssetPool:
        assert profile == self.pool.profile
        assert activation_channel == self.pool.activation_channel
        assert asset_pool_revision_id is None
        return self.pool

    def load_dataset(
        self,
        pool: ResolvedAssetPool,
        *,
        role: str,
        data_root: Path,
        enforce_asset_state: bool = True,
        start: date | None = None,
        end: date | None = None,
        columns: tuple[str, ...] | None = None,
        reference_security_key: str | None = None,
        dataset_subject_key: str | None = None,
    ) -> pd.DataFrame:
        assert pool == self.pool
        assert data_root.is_absolute()
        assert dataset_subject_key is None
        if role == "calendar":
            assert enforce_asset_state is True
            return self.sessions.copy(deep=True)
        assert role == "benchmark_market"
        assert enforce_asset_state is False
        expected_benchmark = (
            "cn:xshg:510300" if self.pool.asset_states[0].market_key == "CN" else "v024:spy"
        )
        assert reference_security_key == expected_benchmark
        frame = self.sessions.loc[:, ["session_date"]].copy(deep=True)
        if self.benchmark_start is not None:
            frame = frame.loc[frame["session_date"].dt.date >= self.benchmark_start].copy()
        if start is not None:
            frame = frame.loc[frame["session_date"].dt.date >= start].copy()
        if end is not None:
            frame = frame.loc[frame["session_date"].dt.date <= end].copy()
        frame["close_adj"] = 1.0
        return frame


class _Plans:
    def __init__(self) -> None:
        self.plan: ExperimentPlan | None = None
        self.actor_key: str | None = None

    def register(self, plan: ExperimentPlan, *, actor_key: str) -> CompiledExperimentPlan:
        self.plan = plan
        self.actor_key = actor_key
        return CompiledExperimentPlan(
            compiled_experiment_id=uuid.uuid5(
                uuid.NAMESPACE_URL, f"compiled:{actor_key}:{plan.fingerprint}"
            ),
            plan_fingerprint=plan.fingerprint,
            actor_key=actor_key,
            compiled_at=datetime(2026, 9, 4, tzinfo=UTC),
        )


def _binding(role: str) -> AssetPoolDatasetBinding:
    fingerprint = sha256_hexdigest({"role": role})
    return AssetPoolDatasetBinding(
        dataset_role=role,
        data_category="test",
        dataset_key="calendar_session" if role == "calendar" else "market_daily_bar",
        dataset_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, f"dataset:{role}"),
        revision_fingerprint=fingerprint,
        quality_assessment_id=uuid.uuid5(uuid.NAMESPACE_URL, f"quality:{role}"),
        coverage_start=date(2006, 1, 3),
        coverage_end=date(2009, 1, 2),
    )


def _pool(*, include_defense_roles: bool = True) -> ResolvedAssetPool:
    roles = ["benchmark_market", "calendar", "valuation_market"]
    if include_defense_roles:
        roles.extend(["equal_weight_benchmark", "treasury_3mo"])
    security_sids = tuple(
        uuid.uuid5(uuid.NAMESPACE_URL, f"security:test-stock:{index}") for index in range(20)
    )
    return ResolvedAssetPool(
        asset_pool_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "asset-pool:test"),
        profile="research_backtest",
        activation_channel="research_test_stock",
        head_generation=1,
        universe_definition_id=uuid.uuid4(),
        universe_key="sp500_historical_free_research",
        membership_mode="reconstructed",
        membership_revision_id=uuid.uuid4(),
        data_binding_set_id=uuid.uuid4(),
        quality_gate_id=uuid.uuid4(),
        knowledge_cutoff_at=datetime(2026, 9, 4, tzinfo=UTC),
        coverage_start=date(2006, 1, 3),
        coverage_end=date(2009, 1, 2),
        release_fingerprint=sha256_hexdigest({"release": "test"}),
        bindings=tuple(
            sorted((_binding(role) for role in roles), key=lambda item: item.dataset_role)
        ),
        asset_states=tuple(
            AssetPoolAssetState(
                security_sid=security_sid,
                listing_sid=uuid.uuid5(uuid.NAMESPACE_URL, f"listing:{security_sid}"),
                security_key=f"TEST{index:02d}",
                name=f"Test {index:02d}",
                market_key="US",
                instrument_family="stock",
                venue_mic="XNYS",
                currency="USD",
                calendar_key="XNYS",
                effective_from=date(2006, 1, 3),
                effective_to=None,
                observed_at=None,
                data_admitted=True,
                reason_codes=(),
            )
            for index, security_sid in enumerate(security_sids)
        ),
    )


def _calendar(calendar_key: str = "XNYS") -> pd.DataFrame:
    return pd.DataFrame(
        {
            "calendar_key": calendar_key,
            "session_date": pd.bdate_range("2006-01-03", "2009-01-02"),
        }
    )


def _ridge_draft() -> ExperimentDraftSelection:
    return ExperimentDraftSelection(
        activation_channel="research_test_stock",
        asset_selection=DraftAssetSelection(),
        signals=(
            DraftSignalSelection(
                selection_key="momentum",
                definition_id="core.total_return.w20",
                transforms=(CrossSectionalRankStep(),),
            ),
        ),
        models=(
            DraftModelSelection(
                selection_key="ridge",
                family_key="ridge_cross_sectional_regression",
                ordered_signal_selection_keys=("momentum",),
                target_key="forward_rank_h5",
                training_preset_key="expanding_daily_ridge_alpha1_standardized_v2",
            ),
        ),
        strategies=(
            DraftStrategySelection(
                selection_key="top10",
                model_selection_key="ridge",
                strategy_variant_key="cross_section_rank_top_k_large_cap",
                strategy_preset_key="k10",
                schedules=("weekly", "monthly"),
                research_mode="exploratory",
            ),
        ),
    )


def test_compiler_resolves_ridge_weekly_and_monthly_into_one_shared_plan(
    tmp_path: Path,
) -> None:
    plans = _Plans()
    compiler = ExperimentCompiler(_AssetPools(_pool(), _calendar()), plans, data_root=tmp_path)

    choices = compiler.window_choices(_ridge_draft())
    assert len(choices) >= 2
    choice = next(item for item in choices if item.is_default)
    assert choice.policy_choice_key == "earliest_complete"
    assert choice.eligibility_algorithm_key == "dynamic_time_local_pool_v1"
    assert choice.minimum_member_coverage_ratio == 0.58
    assert choice.minimum_factor_coverage_ratio == 0.9
    assert choice.active_start_population == 20
    assert choice.factor_ready_start_population == 20
    assert choice.expected_member_start_population == 20
    assert choice.history_dataset_roles == ("calendar", "valuation_market")
    assert choice.result_dataset_roles == (
        "benchmark_market",
        "calendar",
        "valuation_market",
    )
    assert choice.history_coverage_start == date(2006, 1, 3)
    assert choice.result_coverage_start == date(2006, 1, 3)
    assert choice.configuration_coverage_end == date(2009, 1, 2)
    assert choice.window.requested_start == choices[0].window.requested_start
    assert choice.window.input_history_start < choice.window.requested_start
    assert choice.window.first_model_prediction_session <= choice.window.first_decision_session

    compiled = compiler.compile(
        _ridge_draft(),
        window_choice_id=choice.choice_id,
        actor_key="local",
    )

    assert plans.actor_key == "local"
    assert plans.plan is not None
    assert compiled.compiled_experiment_id
    assert compiled.plan_fingerprint == plans.plan.fingerprint
    assert compiled.schedule_keys == ("weekly", "monthly")
    assert compiled.signal_count == 1
    assert compiled.model_count == 1
    assert compiled.branch_count == 4
    assert {item.schedule_key for item in plans.plan.branches} == {"weekly", "monthly"}
    assert len({item.model_member_id for item in plans.plan.branches}) == 1
    assert {item.cost_profile_key for item in plans.plan.branches} == {
        "standard_10bps_per_side",
        "stress_20bps_per_side",
    }
    assert plans.plan.run_context_request.asset_pool_revision_id == _pool().asset_pool_revision_id
    assert plans.plan.run_context_request.asset_selection_mode == "all_pool"
    assert plans.plan.factor_request.definition_ids == ("core.total_return.w20",)


def test_etf_subset_uses_the_operational_family_not_a_descriptive_subtype(
    tmp_path: Path,
) -> None:
    stock_pool = _pool()
    etf_pool = replace(
        stock_pool,
        activation_channel="research_test_etf",
        universe_key="test_etf",
        asset_states=tuple(
            replace(item, instrument_family="etf") for item in stock_pool.asset_states
        ),
    )
    selected = tuple(
        sorted(
            (item.security_sid for item in etf_pool.asset_states[:8]),
            key=str,
        )
    )
    stock_draft = _ridge_draft()
    etf_draft = replace(
        stock_draft,
        activation_channel="research_test_etf",
        asset_selection=DraftAssetSelection(mode="subset", security_sids=selected),
        signals=(
            replace(
                stock_draft.signals[0],
                definition_id="xs.XS003_MOM_12_7",
            ),
        ),
        strategies=(
            DraftStrategySelection(
                selection_key="top3",
                model_selection_key="ridge",
                strategy_variant_key="cross_section_rank_top_k_etf",
                strategy_preset_key="k3",
                schedules=("weekly", "monthly"),
                research_mode="exploratory",
            ),
        ),
    )
    plans = _Plans()
    compiler = ExperimentCompiler(
        _AssetPools(etf_pool, _calendar()),
        plans,
        data_root=tmp_path,
    )

    choices = compiler.window_choices(etf_draft)
    choice = next(item for item in choices if item.is_default)
    compiled = compiler.compile(
        etf_draft,
        window_choice_id=choice.choice_id,
        actor_key="local",
    )

    assert choice.selected_security_count == 8
    assert choice.eligibility_algorithm_key == "strict_fixed_subset_v1"
    assert compiled.branch_count == 4
    assert plans.plan is not None
    assert plans.plan.factor_request.definition_ids == ("xs.XS003_MOM_12_7",)
    assert plans.plan.run_context_request.selected_security_sids == selected
    assert (
        "market_execution_environment_key"
        not in plans.plan.run_context_request.__dataclass_fields__
    )


def test_rsp_spy63_defense_rejects_a_us_etf_asset_pool(tmp_path: Path) -> None:
    stock_pool = _pool()
    etf_pool = replace(
        stock_pool,
        activation_channel="research_test_etf",
        universe_key="us_etf_exact20_research",
        asset_states=tuple(
            replace(item, instrument_family="etf") for item in stock_pool.asset_states
        ),
    )
    base = _ridge_draft()
    draft = replace(
        base,
        activation_channel="research_test_etf",
        strategies=(
            DraftStrategySelection(
                selection_key="top3_defense",
                model_selection_key="ridge",
                strategy_variant_key="cross_section_rank_top_k_etf",
                strategy_preset_key="k3",
                schedules=("weekly",),
                research_mode="exploratory",
                defense_variant_key="rsp_spy63_relative_strength_defense",
            ),
        ),
    )
    compiler = ExperimentCompiler(
        _AssetPools(etf_pool, _calendar()),
        _Plans(),
        data_root=tmp_path,
    )

    with pytest.raises(
        ExperimentCompilationError,
        match=(
            "experiment_defense_does_not_support_asset_pool_identity:"
            "rsp_spy63_relative_strength_defense:US:etf:us_etf_exact20_research"
        ),
    ):
        compiler.window_choices(draft)


def test_cn_etf_pool_compiles_through_its_identity_selected_execution_environment(
    tmp_path: Path,
) -> None:
    us_pool = _pool()
    cn_pool = replace(
        us_pool,
        activation_channel="research_test_cn_etf",
        universe_key="cn_domestic_equity_etf_research",
        asset_states=tuple(
            replace(
                item,
                market_key="CN",
                instrument_family="etf",
                venue_mic="XSHG",
                currency="CNY",
                calendar_key="XSHG",
            )
            for item in us_pool.asset_states
        ),
    )
    draft = replace(
        _ridge_draft(),
        activation_channel="research_test_cn_etf",
        signals=(
            replace(
                _ridge_draft().signals[0],
                definition_id="xs.XS019_PRICE_DELAY_52W",
            ),
        ),
        strategies=(
            DraftStrategySelection(
                selection_key="top3",
                model_selection_key="ridge",
                strategy_variant_key="cross_section_rank_top_k_etf",
                strategy_preset_key="k3",
                schedules=("weekly", "monthly"),
                research_mode="exploratory",
            ),
        ),
    )
    plans = _Plans()
    compiler = ExperimentCompiler(
        _AssetPools(cn_pool, _calendar("XSHG")),
        plans,
        data_root=tmp_path,
    )

    choice = next(item for item in compiler.window_choices(draft) if item.is_default)
    compiled = compiler.compile(
        draft,
        window_choice_id=choice.choice_id,
        actor_key="local",
    )

    assert compiled.branch_count == 4
    assert plans.plan is not None
    assert plans.plan.run_context_request.activation_channel == "research_test_cn_etf"
    assert "benchmark_market" in plans.plan.run_context_request.history_dataset_roles


def test_cn_etf_rejects_a_fixed_spy_context_until_spy_is_bound_separately(
    tmp_path: Path,
) -> None:
    us_pool = _pool()
    cn_pool = replace(
        us_pool,
        activation_channel="research_test_cn_etf",
        universe_key="cn_domestic_equity_etf_research",
        asset_states=tuple(
            replace(
                item,
                market_key="CN",
                instrument_family="etf",
                venue_mic="XSHG",
                currency="CNY",
                calendar_key="XSHG",
            )
            for item in us_pool.asset_states
        ),
    )
    base = _ridge_draft()
    draft = replace(
        base,
        activation_channel=cn_pool.activation_channel,
        signals=(
            DraftSignalSelection(
                selection_key="us_market_context",
                definition_id="context.SPY_RET_21",
                transforms=(SignedViewStep(direction=1),),
                broadcast_context=True,
            ),
        ),
        models=(
            replace(
                base.models[0],
                ordered_signal_selection_keys=("us_market_context",),
            ),
        ),
        strategies=(
            DraftStrategySelection(
                selection_key="top3",
                model_selection_key="ridge",
                strategy_variant_key="cross_section_rank_top_k_etf",
                strategy_preset_key="k3",
                schedules=("weekly",),
                research_mode="exploratory",
            ),
        ),
    )

    compiler = ExperimentCompiler(
        _AssetPools(cn_pool, _calendar("XSHG")),
        _Plans(),
        data_root=tmp_path,
    )

    with pytest.raises(
        ExperimentCompilationError,
        match=(
            "experiment_fixed_reference_is_not_bound_to_asset_pool:"
            "context.SPY_RET_21:SPY.close_adj:v024:spy"
        ),
    ):
        compiler.window_choices(draft)


def test_window_uses_selected_factor_history_instead_of_a_fixed_warmup(
    tmp_path: Path,
) -> None:
    compiler = ExperimentCompiler(_AssetPools(_pool(), _calendar()), _Plans(), data_root=tmp_path)
    short = compiler.window_choices(_ridge_draft())[0]
    long_draft = replace(
        _ridge_draft(),
        signals=(
            replace(
                _ridge_draft().signals[0],
                definition_id="core.total_return.w252",
            ),
        ),
    )
    long = compiler.window_choices(long_draft)[0]

    assert short.required_factor_history_sessions == 20
    assert long.required_factor_history_sessions == 252
    assert long.window.requested_start > short.window.requested_start


def test_compile_rejects_an_invalid_or_stale_backend_window_choice(tmp_path: Path) -> None:
    compiler = ExperimentCompiler(
        _AssetPools(_pool(), _calendar()),
        _Plans(),
        data_root=tmp_path,
    )

    with pytest.raises(
        ExperimentCompilationError,
        match="experiment_window_choice_is_invalid_or_stale",
    ):
        compiler.compile(
            _ridge_draft(),
            window_choice_id="0" * 64,
            actor_key="local",
        )


def test_subset_window_waits_for_every_selected_security_and_pins_the_whitelist(
    tmp_path: Path,
) -> None:
    pool = _pool()
    states = list(pool.asset_states)
    states[0] = replace(states[0], effective_from=date(2007, 1, 3))
    pool = replace(pool, asset_states=tuple(states))
    selected = tuple(sorted((item.security_sid for item in states[:10]), key=str))
    draft = replace(
        _ridge_draft(),
        asset_selection=DraftAssetSelection(mode="subset", security_sids=selected),
    )
    plans = _Plans()
    compiler = ExperimentCompiler(_AssetPools(pool, _calendar()), plans, data_root=tmp_path)

    choice = compiler.window_choices(draft)[0]

    assert choice.asset_selection_mode == "subset"
    assert choice.eligibility_algorithm_key == "strict_fixed_subset_v1"
    assert choice.selected_security_count == 10
    assert choice.minimum_strategy_population == 10
    assert choice.minimum_member_coverage_ratio == 1.0
    assert choice.active_start_population == 10
    assert choice.factor_ready_start_population == 10
    assert choice.expected_member_start_population is None
    assert choice.window.input_history_start == date(2007, 1, 3)
    assert choice.window.requested_start > choice.window.input_history_start
    compiler.compile(draft, window_choice_id=choice.choice_id, actor_key="local")
    assert plans.plan is not None
    assert plans.plan.run_context_request.asset_selection_mode == "subset"
    assert plans.plan.run_context_request.selected_security_sids == selected


def test_subset_rejects_a_security_outside_the_quality_passed_pool(tmp_path: Path) -> None:
    draft = replace(
        _ridge_draft(),
        asset_selection=DraftAssetSelection(
            mode="subset",
            security_sids=(uuid.uuid4(),),
        ),
    )
    compiler = ExperimentCompiler(_AssetPools(_pool(), _calendar()), _Plans(), data_root=tmp_path)

    with pytest.raises(ExperimentCompilationError, match="asset_subset_escapes_asset_pool"):
        compiler.window_choices(draft)


def test_window_resolves_result_coverage_without_stealing_factor_warmup(
    tmp_path: Path,
) -> None:
    pool = _pool()
    benchmark_start = date(2007, 7, 2)
    pool = replace(
        pool,
        bindings=tuple(
            replace(item, coverage_start=benchmark_start)
            if item.dataset_role == "benchmark_market"
            else item
            for item in pool.bindings
        ),
    )
    compiler = ExperimentCompiler(_AssetPools(pool, _calendar()), _Plans(), data_root=tmp_path)

    choice = compiler.window_choices(_ridge_draft())[0]

    assert choice.window.requested_start == benchmark_start
    assert choice.window.input_history_start < benchmark_start
    assert choice.history_coverage_start == date(2006, 1, 3)
    assert choice.result_coverage_start == benchmark_start


def test_window_uses_the_benchmark_subjects_actual_first_price(
    tmp_path: Path,
) -> None:
    benchmark_start = date(2007, 7, 2)
    compiler = ExperimentCompiler(
        _AssetPools(_pool(), _calendar(), benchmark_start=benchmark_start),
        _Plans(),
        data_root=tmp_path,
    )

    choice = compiler.window_choices(_ridge_draft())[0]

    assert choice.window.requested_start == benchmark_start
    assert choice.window.input_history_start < benchmark_start
    assert choice.result_coverage_start == benchmark_start


def test_window_pushes_warmup_after_a_factor_input_coverage_boundary(
    tmp_path: Path,
) -> None:
    pool = _pool()
    valuation_start = date(2007, 1, 3)
    pool = replace(
        pool,
        bindings=tuple(
            replace(item, coverage_start=valuation_start)
            if item.dataset_role == "valuation_market"
            else item
            for item in pool.bindings
        ),
    )
    compiler = ExperimentCompiler(_AssetPools(pool, _calendar()), _Plans(), data_root=tmp_path)

    choice = compiler.window_choices(_ridge_draft())[0]

    assert choice.history_coverage_start == valuation_start
    assert choice.window.input_history_start >= valuation_start
    assert choice.window.requested_start > choice.window.input_history_start


def test_defense_adds_its_factor_and_weekly_readiness_without_adding_a_weekly_branch(
    tmp_path: Path,
) -> None:
    plans = _Plans()
    compiler = ExperimentCompiler(_AssetPools(_pool(), _calendar()), plans, data_root=tmp_path)
    base = _ridge_draft()
    draft = replace(
        base,
        models=(
            DraftModelSelection(
                selection_key="identity",
                family_key="single_signal_identity",
                ordered_signal_selection_keys=("momentum",),
            ),
        ),
        strategies=(
            DraftStrategySelection(
                selection_key="top10_defense",
                model_selection_key="identity",
                strategy_variant_key="cross_section_rank_top_k_large_cap",
                strategy_preset_key="k10",
                schedules=("monthly",),
                research_mode="exploratory",
                defense_variant_key="rsp_spy63_relative_strength_defense",
            ),
        ),
    )

    choice = next(item for item in compiler.window_choices(draft) if item.is_default)
    assert "equal_weight_benchmark" in choice.history_dataset_roles
    assert "benchmark_market" in choice.history_dataset_roles
    assert "treasury_3mo" in choice.result_dataset_roles
    compiled = compiler.compile(draft, window_choice_id=choice.choice_id, actor_key="local")

    assert compiled.schedule_keys == ("weekly", "monthly")
    assert compiled.branch_count == 2
    assert plans.plan is not None
    assert {item.schedule_key for item in plans.plan.branches} == {"monthly"}
    source_factor_definition_id = (
        current_research_method_registry().defense_source_factor_definition_id(
            "rsp_spy63_relative_strength_defense"
        )
    )
    assert source_factor_definition_id in plans.plan.factor_request.definition_ids


def test_product_target_plan_uses_production_inputs_without_requiring_cash_accrual(
    tmp_path: Path,
) -> None:
    research_pool = _pool()
    production_pool = replace(
        research_pool,
        profile="production_current",
        activation_channel="production_us_stock_sp500_current",
        bindings=tuple(
            item for item in research_pool.bindings if item.dataset_role != "treasury_3mo"
        ),
    )
    base = _ridge_draft()
    production_draft = replace(
        base,
        profile="production_current",
        activation_channel=production_pool.activation_channel,
        strategies=(
            replace(
                base.strategies[0],
                schedules=("weekly",),
                defense_variant_key="rsp_spy63_relative_strength_defense",
            ),
        ),
    )
    compiler = ExperimentCompiler(
        _AssetPools(production_pool, _calendar()),
        _Plans(),
        data_root=tmp_path,
    )

    plan, choice = compiler.build_plan(production_draft, target_only=True)

    assert plan.run_context_request.profile == "production_current"
    assert "equal_weight_benchmark" in choice.history_dataset_roles
    assert "treasury_3mo" not in choice.result_dataset_roles
    assert "treasury_3mo" not in plan.run_context_request.result_dataset_roles
    with pytest.raises(
        ExperimentCompilationError,
        match="experiment_asset_pool_lacks_required_roles.*treasury_3mo",
    ):
        compiler.build_plan(production_draft)


def test_defense_fails_closed_when_the_asset_pool_lacks_required_reference_roles(
    tmp_path: Path,
) -> None:
    plans = _Plans()
    compiler = ExperimentCompiler(
        _AssetPools(_pool(include_defense_roles=False), _calendar()),
        plans,
        data_root=tmp_path,
    )
    base = _ridge_draft()
    draft = replace(
        base,
        strategies=(
            replace(
                base.strategies[0],
                defense_variant_key="rsp_spy63_relative_strength_defense",
            ),
        ),
    )

    with pytest.raises(
        ExperimentCompilationError,
        match="experiment_asset_pool_lacks_required_roles",
    ):
        compiler.window_choices(draft)


def test_timing_selection_reaches_resolver_and_changes_plan_identity(tmp_path: Path) -> None:
    from style_rotation.experiment.compilation import DraftTimingSelection

    base = _ridge_draft()
    seen = []

    def resolve(plan, bindings):
        seen.append((plan, bindings))
        return plan

    compiler = ExperimentCompiler(
        _AssetPools(_pool(), _calendar()), _Plans(), data_root=tmp_path, timing_resolver=resolve
    )
    ordinary, _ = compiler.build_plan(base)
    timing = DraftTimingSelection(
        "market_expanding_q80_q60_f0",
        "core.normalized_atr.w20",
        base.activation_channel,
        "v024:spy",
    )
    draft = replace(base, strategies=tuple(replace(s, timing=timing) for s in base.strategies))
    timed, _ = compiler.build_plan(draft)
    assert timed.fingerprint != ordinary.fingerprint
    assert len(seen) == 1
    assert len(seen[0][1]) == len(timed.branches)
    assert all(binding[1] == timing for binding in seen[0][1])


def test_timing_cannot_be_silently_ignored_without_a_resolver(tmp_path: Path) -> None:
    from style_rotation.experiment.compilation import DraftTimingSelection

    base = _ridge_draft()
    timing = DraftTimingSelection(
        "market_expanding_q80_q60_f0",
        "core.normalized_atr.w20",
        base.activation_channel,
        "v024:spy",
    )
    draft = replace(base, strategies=tuple(replace(s, timing=timing) for s in base.strategies))
    compiler = ExperimentCompiler(_AssetPools(_pool(), _calendar()), _Plans(), data_root=tmp_path)
    with pytest.raises(ExperimentCompilationError, match="experiment_timing_runtime_unavailable"):
        compiler.build_plan(draft)


def test_missing_cache_manifest_is_a_cold_miss_but_corrupt_file_is_not(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from style_rotation.factor.series import PostgresFactorSeriesRepository

    revision = SimpleNamespace(manifest_path=tmp_path / "missing.json")
    assert PostgresFactorSeriesRepository._available_revision(revision) is None
    revision.manifest_path.write_text("invalid JSON")
    assert PostgresFactorSeriesRepository._available_revision(revision) is revision
