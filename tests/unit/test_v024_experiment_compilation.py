from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import (
    AssetPoolDatasetBinding,
    AssetPoolEligibility,
    ResolvedAssetPool,
)
from style_rotation.experiment.compilation import (
    DraftModelSelection,
    DraftSignalSelection,
    DraftStrategySelection,
    ExperimentCompilationError,
    ExperimentCompiler,
    ExperimentDraftSelection,
)
from style_rotation.experiment.runtime import ExperimentPlan
from style_rotation.experiment.session import CompiledExperimentPlan
from style_rotation.signal.views import CrossSectionalRankStep
from style_rotation.strategy.defense import SOURCE_FACTOR_DEFINITION_ID


class _AssetPools:
    def __init__(self, pool: ResolvedAssetPool, sessions: pd.DataFrame) -> None:
        self.pool = pool
        self.sessions = sessions

    def resolve(
        self,
        *,
        profile: str,
        activation_channel: str,
        asset_pool_revision_id: uuid.UUID | None = None,
    ) -> ResolvedAssetPool:
        assert profile == "research_backtest"
        assert activation_channel == self.pool.activation_channel
        assert asset_pool_revision_id is None
        return self.pool

    def load_dataset(
        self,
        pool: ResolvedAssetPool,
        *,
        role: str,
        data_root: Path,
        enforce_eligibility: bool = True,
    ) -> pd.DataFrame:
        assert pool == self.pool
        assert role == "calendar"
        assert data_root.is_absolute()
        assert enforce_eligibility is True
        return self.sessions.copy(deep=True)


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
    security_sid = uuid.uuid5(uuid.NAMESPACE_URL, "security:test-stock")
    return ResolvedAssetPool(
        asset_pool_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "asset-pool:test"),
        profile="research_backtest",
        activation_channel="research_test_stock",
        head_generation=1,
        universe_definition_id=uuid.uuid4(),
        universe_key="test_stock",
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
        eligibility=(
            AssetPoolEligibility(
                security_sid=security_sid,
                listing_sid=uuid.uuid4(),
                security_key="TEST",
                name="Test",
                asset_class="equity",
                instrument_type="common_stock",
                venue_mic="XNYS",
                currency="USD",
                calendar_key="XNYS",
                effective_from=date(2006, 1, 3),
                effective_to=None,
                observed_at=None,
                eligible=True,
                reason_codes=(),
            ),
        ),
    )


def _calendar() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "calendar_key": "XNYS",
            "session_date": pd.bdate_range("2006-01-03", "2009-01-02"),
        }
    )


def _ridge_draft() -> ExperimentDraftSelection:
    return ExperimentDraftSelection(
        activation_channel="research_test_stock",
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
    assert len(choices) == 1
    choice = choices[0]
    assert choice.policy_choice_key == "full_cycle_2007"
    assert choice.window.requested_start == date(2007, 1, 3)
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
    assert plans.plan.factor_request.definition_ids == ("core.total_return.w20",)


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

    choice = compiler.window_choices(draft)[0]
    compiled = compiler.compile(draft, window_choice_id=choice.choice_id, actor_key="local")

    assert compiled.schedule_keys == ("weekly", "monthly")
    assert compiled.branch_count == 2
    assert plans.plan is not None
    assert {item.schedule_key for item in plans.plan.branches} == {"monthly"}
    assert SOURCE_FACTOR_DEFINITION_ID in plans.plan.factor_request.definition_ids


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
