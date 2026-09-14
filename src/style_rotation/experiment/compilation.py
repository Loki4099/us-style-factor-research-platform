"""Compile a browser-session research draft into one server-owned v0.24 plan.

The browser is allowed to describe research choices, but it never supplies a
resolved date window, Dataset identity, Asset Pool revision, runtime member ID,
or transaction-cost branch.  Those identities are derived here from the
currently activated, quality-passed Asset Pool and the frozen v0.24 registries.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Literal, Protocol, cast

import pandas as pd
from sqlalchemy import Engine

from style_rotation.catalog.research_methods import (
    ModelDefinitionSeed,
    current_research_method_registry,
    required_strategy_population,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import (
    AssetPoolProfile,
    AssetPoolService,
    ResolvedAssetPool,
)
from style_rotation.experiment.asset_eligibility import (
    AssetEligibilityAlgorithmKey,
    AssetEligibilityError,
    AssetEligibilityTimeline,
    build_dynamic_pool_eligibility,
    build_strict_subset_eligibility,
)
from style_rotation.experiment.market_environment import (
    MarketExecutionEnvironmentError,
    resolve_market_execution_environment,
)
from style_rotation.experiment.run_context import ResolvedRunWindow, RunContextRequest
from style_rotation.experiment.runtime import (
    ExperimentBranchRequest,
    ExperimentPlan,
)
from style_rotation.experiment.session import CompiledExperimentPlan, ExperimentTaskControl
from style_rotation.factor.feature_packs import AssetType
from style_rotation.factor.input import definition_field_keys
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.library_contracts import (
    DerivedInputSpec,
    ExpressionNode,
    FactorDefinition,
)
from style_rotation.factor.materialization import FactorMaterializationRequest
from style_rotation.model.runtime import ModelRunRequest
from style_rotation.signal.views import (
    CompiledSignalView,
    SignalTransformStep,
    SignalViewCompileRequest,
    compile_signal_view,
)
from style_rotation.strategy.runtime import DefenseVariantKey, ResearchMode

ScheduleKey = Literal["weekly", "monthly"]
AssetSelectionMode = Literal["all_pool", "subset"]

_SELECTION_KEY_PATTERN_DESCRIPTION = "letters, digits, dot, underscore, and hyphen"


class ExperimentCompilationError(ValueError):
    """A browser draft cannot be resolved into one legal v0.24 experiment."""


class _AssetPoolBoundary(Protocol):
    def resolve(
        self,
        *,
        profile: AssetPoolProfile,
        activation_channel: str,
        asset_pool_revision_id: uuid.UUID | None = None,
    ) -> ResolvedAssetPool: ...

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
    ) -> pd.DataFrame: ...


class _PlanRegistrar(Protocol):
    def register(self, plan: ExperimentPlan, *, actor_key: str) -> CompiledExperimentPlan: ...


@dataclass(frozen=True, slots=True)
class DraftSignalSelection:
    selection_key: str
    definition_id: str
    transforms: tuple[SignalTransformStep, ...]
    broadcast_context: bool = False


@dataclass(frozen=True, slots=True)
class DraftModelSelection:
    selection_key: str
    family_key: str
    ordered_signal_selection_keys: tuple[str, ...]
    target_key: str | None = None
    training_preset_key: str | None = None
    dimension_keys: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DraftTimingSelection:
    method_key: str
    factor_definition_id: str
    anchor_activation_channel: str
    anchor_security: str


@dataclass(frozen=True, slots=True)
class DraftStrategySelection:
    selection_key: str
    model_selection_key: str
    strategy_variant_key: str
    strategy_preset_key: str
    schedules: tuple[ScheduleKey, ...]
    research_mode: ResearchMode
    defense_variant_key: DefenseVariantKey = "none"
    timing: DraftTimingSelection | None = None


@dataclass(frozen=True, slots=True)
class DraftAssetSelection:
    mode: AssetSelectionMode = "all_pool"
    security_sids: tuple[uuid.UUID, ...] = ()


@dataclass(frozen=True, slots=True)
class ExperimentDraftSelection:
    """The complete non-persistent, high-level draft accepted from a browser."""

    activation_channel: str
    signals: tuple[DraftSignalSelection, ...]
    models: tuple[DraftModelSelection, ...]
    strategies: tuple[DraftStrategySelection, ...]
    asset_selection: DraftAssetSelection
    profile: AssetPoolProfile = "research_backtest"


@dataclass(frozen=True, slots=True)
class ExperimentWindowChoice:
    choice_id: str
    policy_choice_key: str
    label: str
    is_default: bool
    asset_pool_revision_id: uuid.UUID
    asset_pool_release_fingerprint: str
    asset_selection_mode: AssetSelectionMode
    eligibility_algorithm_key: AssetEligibilityAlgorithmKey
    selected_security_count: int
    required_factor_history_sessions: int
    required_model_readiness_sessions: int
    minimum_strategy_population: int
    required_start_population: int
    active_start_population: int
    factor_ready_start_population: int
    expected_member_start_population: int | None
    minimum_member_coverage_ratio: float
    minimum_factor_coverage_ratio: float
    history_dataset_roles: tuple[str, ...]
    result_dataset_roles: tuple[str, ...]
    history_coverage_start: date
    result_coverage_start: date
    configuration_coverage_end: date
    window: ResolvedRunWindow


@dataclass(frozen=True, slots=True)
class ExperimentCompilation:
    compiled_experiment_id: uuid.UUID
    plan_fingerprint: str
    compiled_at: datetime
    window_choice_id: str
    asset_pool_revision_id: uuid.UUID
    market_execution_environment_key: str
    signal_count: int
    model_count: int
    branch_count: int
    schedule_keys: tuple[ScheduleKey, ...]


@dataclass(frozen=True, slots=True)
class _ResolvedDraft:
    pool: ResolvedAssetPool
    market_execution_environment_key: str
    asset_selection_mode: AssetSelectionMode
    selected_security_sids: tuple[uuid.UUID, ...]
    factor_definition_ids: tuple[str, ...]
    signal_views: tuple[CompiledSignalView, ...]
    model_requests: tuple[ModelRunRequest, ...]
    strategies: tuple[tuple[DraftStrategySelection, str, str], ...]
    schedule_keys: tuple[ScheduleKey, ...]
    history_dataset_roles: tuple[str, ...]
    result_dataset_roles: tuple[str, ...]
    selection_fingerprint: str


@dataclass(frozen=True, slots=True)
class _ConfigurationDatasetCoverage:
    history_roles: tuple[str, ...]
    result_roles: tuple[str, ...]
    history_start: date
    result_start: date
    common_end: date


class ExperimentCompiler:
    """Resolve legal choices and register one immutable server-owned plan."""

    def __init__(
        self,
        asset_pools: _AssetPoolBoundary,
        tasks: _PlanRegistrar,
        *,
        data_root: Path,
        timing_resolver: Callable[
            [ExperimentPlan, tuple[tuple[uuid.UUID, DraftTimingSelection], ...]], ExperimentPlan
        ]
        | None = None,
    ) -> None:
        self._asset_pools = asset_pools
        self._tasks = tasks
        self._data_root = data_root.resolve()
        self._timing_resolver = timing_resolver

    @classmethod
    def from_engine(
        cls,
        engine: Engine,
        tasks: ExperimentTaskControl,
        *,
        data_root: Path,
    ) -> ExperimentCompiler:
        """Construct the production compiler from the unique Asset Pool gateway."""

        return cls(AssetPoolService(engine), tasks, data_root=data_root)

    def window_choices(
        self,
        selection: ExperimentDraftSelection,
    ) -> tuple[ExperimentWindowChoice, ...]:
        resolved = self._resolve_draft(selection)
        return self._window_choices(resolved)

    def compile(
        self,
        selection: ExperimentDraftSelection,
        *,
        window_choice_id: str,
        actor_key: str,
    ) -> ExperimentCompilation:
        resolved = self._resolve_draft(selection)
        choice = self._select_window_choice(
            resolved,
            window_choice_id=window_choice_id,
        )
        plan = self._build_plan(selection, resolved=resolved, choice=choice)
        registered = self._tasks.register(plan, actor_key=actor_key)
        return ExperimentCompilation(
            compiled_experiment_id=registered.compiled_experiment_id,
            plan_fingerprint=registered.plan_fingerprint,
            compiled_at=registered.compiled_at,
            window_choice_id=choice.choice_id,
            asset_pool_revision_id=resolved.pool.asset_pool_revision_id,
            market_execution_environment_key=(resolved.market_execution_environment_key),
            signal_count=len(resolved.signal_views),
            model_count=len(resolved.model_requests),
            branch_count=len(plan.branches),
            schedule_keys=resolved.schedule_keys,
        )

    def build_plan(
        self,
        selection: ExperimentDraftSelection,
        *,
        window_choice_id: str | None = None,
        target_only: bool = False,
        required_start_session: date | None = None,
    ) -> tuple[ExperimentPlan, ExperimentWindowChoice]:
        """Build one immutable plan without registering a browser task.

        Product recommendation runs use this same compiler with the
        ``production_current`` profile and stop after target construction.
        """

        resolved = self._resolve_draft(
            selection,
            include_reserve_accrual=not target_only,
        )
        choice = self._select_window_choice(
            resolved,
            window_choice_id=window_choice_id,
            required_start_session=required_start_session,
        )
        return self._build_plan(selection, resolved=resolved, choice=choice), choice

    def _select_window_choice(
        self,
        resolved: _ResolvedDraft,
        *,
        window_choice_id: str | None,
        required_start_session: date | None = None,
    ) -> ExperimentWindowChoice:
        choices = self._window_choices(resolved)
        if required_start_session is not None:
            choices = tuple(
                item
                for item in choices
                if item.window.first_decision_session <= required_start_session
            )
            if not choices:
                raise ExperimentCompilationError("product_history_window_is_unavailable")
        if resolved.pool.profile == "production_current":
            choices = tuple(
                c for c in choices if c.window.result_end_session == c.configuration_coverage_end
            )
            if not choices:
                raise ExperimentCompilationError("product_window_does_not_reach_current_coverage")
        if (
            resolved.pool.profile == "production_current"
            and required_start_session is None
            and window_choice_id is None
            and all(
                model.family_key == "flat_equal_weight_mean" for model in resolved.model_requests
            )
        ):
            # A stateless equal-weight score has no fitted history. Choose the
            # latest fully warmed window, avoiding unrelated historical outages.
            return max(choices, key=lambda c: c.window.first_decision_session)
        choice = (
            next((item for item in choices if item.choice_id == window_choice_id), None)
            if window_choice_id is not None
            else next((item for item in choices if item.is_default), choices[0])
        )
        if choice is None:
            raise ExperimentCompilationError("experiment_window_choice_is_invalid_or_stale")
        return choice

    def _build_plan(
        self,
        selection: ExperimentDraftSelection,
        *,
        resolved: _ResolvedDraft,
        choice: ExperimentWindowChoice,
    ) -> ExperimentPlan:
        branches = self._branches(resolved, window=choice.window)
        plan = ExperimentPlan(
            task_id=uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"migratorybird:v0.24:unsubmitted-plan:{resolved.selection_fingerprint}:{choice.choice_id}",
            ),
            run_context_request=RunContextRequest(
                profile=selection.profile,
                activation_channel=selection.activation_channel,
                asset_pool_revision_id=resolved.pool.asset_pool_revision_id,
                window=choice.window,
                factor_dataset_ids=(),
                asset_selection_mode=resolved.asset_selection_mode,
                selected_security_sids=(
                    resolved.selected_security_sids
                    if resolved.asset_selection_mode == "subset"
                    else ()
                ),
                history_dataset_roles=resolved.history_dataset_roles,
                result_dataset_roles=resolved.result_dataset_roles,
            ),
            factor_request=FactorMaterializationRequest(
                definition_ids=resolved.factor_definition_ids,
            ),
            signal_views=resolved.signal_views,
            model_requests=resolved.model_requests,
            branches=branches,
        )

        bindings = tuple(
            (branch.cell_request_id, item.timing)
            for item, model_id, strategy_id in resolved.strategies
            for branch in branches
            if item.timing is not None
            and branch.model_member_id == model_id
            and branch.strategy_member_id == strategy_id
        )
        if bindings:
            if self._timing_resolver is None:
                raise ExperimentCompilationError("experiment_timing_runtime_unavailable")
            if any(
                item.timing is not None and item.defense_variant_key != "none"
                for item, _, _ in resolved.strategies
            ):
                raise ExperimentCompilationError("experiment_timing_conflicts_with_defense")
            plan = self._timing_resolver(plan, bindings)
        return plan

    def _resolve_draft(
        self,
        selection: ExperimentDraftSelection,
        *,
        include_reserve_accrual: bool = True,
    ) -> _ResolvedDraft:
        _validate_selection_shape(selection)
        pool = self._asset_pools.resolve(
            profile=selection.profile,
            activation_channel=selection.activation_channel,
        )
        selected_security_sids = _resolve_asset_selection(
            pool,
            selection=selection.asset_selection,
        )
        try:
            runtime_scope = pool.runtime_scope(
                visible_security_sids=frozenset(selected_security_sids)
            )
        except ValueError as error:
            raise ExperimentCompilationError(str(error)) from error
        if len(runtime_scope.market_keys) != 1:
            raise ExperimentCompilationError("experiment_asset_selection_spans_multiple_markets")
        if len(runtime_scope.currencies) != 1:
            raise ExperimentCompilationError(
                "experiment_asset_selection_requires_currency_conversion"
            )
        if len(runtime_scope.instrument_families) != 1:
            raise ExperimentCompilationError(
                "experiment_asset_selection_spans_multiple_instrument_families"
            )
        try:
            market_environment = resolve_market_execution_environment(runtime_scope)
        except MarketExecutionEnvironmentError as error:
            raise ExperimentCompilationError(f"experiment_{error}") from error
        instrument_family = runtime_scope.instrument_families[0]
        if instrument_family not in {"stock", "etf"}:
            raise ExperimentCompilationError(
                f"experiment_instrument_family_is_not_supported:{instrument_family}"
            )
        asset_type = cast(AssetType, instrument_family)
        signals_by_key: dict[str, CompiledSignalView] = {}
        for signal_selection in selection.signals:
            signals_by_key[signal_selection.selection_key] = compile_signal_view(
                SignalViewCompileRequest(
                    definition_id=signal_selection.definition_id,
                    asset_type=asset_type,
                    asset_context_fingerprint=pool.release_fingerprint,
                    transforms=signal_selection.transforms,
                    broadcast_context=signal_selection.broadcast_context,
                )
            )
        signal_views = tuple(sorted(signals_by_key.values(), key=lambda item: item.signal_view_id))
        if len({item.signal_view_id for item in signal_views}) != len(signal_views):
            raise ExperimentCompilationError(
                "experiment_signal_selections_are_semantically_duplicated"
            )

        registry = current_research_method_registry()
        model_ids_by_key: dict[str, str] = {}
        model_requests: list[ModelRunRequest] = []
        for model_selection in selection.models:
            model_definition = registry.model(model_selection.family_key)
            signal_ids = tuple(
                signals_by_key[key].signal_view_id
                for key in model_selection.ordered_signal_selection_keys
            )
            _validate_model_axes(model_selection, definition=model_definition)
            member_document = {
                "family_key": model_selection.family_key,
                "ordered_signal_definition_ids": signal_ids,
                "target_key": model_selection.target_key,
                "training_preset_key": model_selection.training_preset_key,
                "dimension_keys": model_selection.dimension_keys,
            }
            member_id = f"model.{sha256_hexdigest(member_document)[:24]}"
            model_ids_by_key[model_selection.selection_key] = member_id
            model_requests.append(
                ModelRunRequest(
                    model_member_id=member_id,
                    family_key=model_selection.family_key,
                    ordered_signal_definition_ids=signal_ids,
                    target_key=model_selection.target_key,
                    training_preset_key=model_selection.training_preset_key,
                    dimension_keys=model_selection.dimension_keys,
                )
            )
        if len({item.model_member_id for item in model_requests}) != len(model_requests):
            raise ExperimentCompilationError(
                "experiment_model_selections_are_semantically_duplicated"
            )
        canonical_model_requests = tuple(
            sorted(model_requests, key=lambda item: item.model_member_id)
        )

        strategy_definitions = {item.variant_key: item for item in registry.strategies}
        preset_keys = {
            (item.strategy_variant_key, item.preset_key) for item in registry.strategy_presets
        }
        resolved_strategies: list[tuple[DraftStrategySelection, str, str]] = []
        schedule_keys: set[ScheduleKey] = set()
        for strategy_selection in selection.strategies:
            strategy_definition = strategy_definitions.get(strategy_selection.strategy_variant_key)
            if strategy_definition is None:
                raise ExperimentCompilationError(
                    f"experiment_strategy_is_unknown:{strategy_selection.strategy_variant_key}"
                )
            if (
                strategy_selection.strategy_variant_key,
                strategy_selection.strategy_preset_key,
            ) not in preset_keys:
                raise ExperimentCompilationError("experiment_strategy_preset_is_unknown")
            if not set(strategy_selection.schedules).issubset(
                strategy_definition.decision_schedule_keys
            ):
                raise ExperimentCompilationError("experiment_strategy_schedule_is_not_supported")
            if instrument_family not in set(strategy_definition.applicable_instrument_families):
                raise ExperimentCompilationError(
                    f"experiment_strategy_does_not_support_instrument_family:{instrument_family}"
                )
            if strategy_selection.defense_variant_key != "none":
                defenses = {value.variant_key: value for value in registry.defenses}
                defense = defenses.get(strategy_selection.defense_variant_key)
                if defense is None:
                    raise ExperimentCompilationError("experiment_defense_is_unknown")
                if (
                    strategy_selection.research_mode == "formal"
                    and defense.research_status != "formal"
                ):
                    raise ExperimentCompilationError("experiment_defense_is_not_formal_eligible")
                if (
                    runtime_scope.market_keys[0] not in set(defense.applicable_market_keys)
                    or instrument_family not in set(defense.applicable_instrument_families)
                    or pool.universe_key not in set(defense.required_universe_keys)
                ):
                    raise ExperimentCompilationError(
                        "experiment_defense_does_not_support_asset_pool_identity:"
                        f"{strategy_selection.defense_variant_key}:"
                        f"{runtime_scope.market_keys[0]}:{instrument_family}:"
                        f"{pool.universe_key}"
                    )
                schedule_keys.add("weekly")
            schedule_keys.update(strategy_selection.schedules)
            model_member_id = model_ids_by_key[strategy_selection.model_selection_key]
            strategy_document = {
                "model_member_id": model_member_id,
                "strategy_variant_key": strategy_selection.strategy_variant_key,
                "strategy_preset_key": strategy_selection.strategy_preset_key,
                "research_mode": strategy_selection.research_mode,
                "defense_variant_key": strategy_selection.defense_variant_key,
            }
            strategy_member_id = f"strategy.{sha256_hexdigest(strategy_document)[:24]}"
            resolved_strategies.append((strategy_selection, model_member_id, strategy_member_id))
        if len({item[2] for item in resolved_strategies}) != len(resolved_strategies):
            raise ExperimentCompilationError(
                "experiment_strategy_selections_are_semantically_duplicated"
            )
        canonical_strategies = tuple(sorted(resolved_strategies, key=lambda item: item[2]))

        factor_ids = {item.definition_id for item in selection.signals}
        defense_variant_keys = tuple(
            sorted(
                {
                    item.defense_variant_key
                    for item in selection.strategies
                    if item.defense_variant_key != "none"
                }
            )
        )
        factor_ids.update(
            registry.defense_source_factor_definition_id(variant_key)
            for variant_key in defense_variant_keys
        )
        canonical_factor_ids = tuple(sorted(factor_ids))
        history_dataset_roles, result_dataset_roles = _required_dataset_roles(
            pool,
            market_environment_key=market_environment.environment_key,
            definition_ids=canonical_factor_ids,
            defense_variant_keys=defense_variant_keys,
            include_reserve_accrual=include_reserve_accrual,
        )
        selection_fingerprint = sha256_hexdigest(
            {
                "schema": "migratory_bird.browser_experiment_draft.v0.24",
                "profile": selection.profile,
                "execution_scope": (
                    "backtest_and_targets" if include_reserve_accrual else "product_targets_only"
                ),
                "activation_channel": selection.activation_channel,
                "asset_pool_revision_id": pool.asset_pool_revision_id,
                "asset_pool_release_fingerprint": pool.release_fingerprint,
                "market_execution_environment_key": (market_environment.environment_key),
                "asset_selection_mode": selection.asset_selection.mode,
                "selected_security_sids": selected_security_sids,
                "signal_fingerprints": tuple(item.signal_fingerprint for item in signal_views),
                "model_requests": canonical_model_requests,
                "history_dataset_roles": history_dataset_roles,
                "result_dataset_roles": result_dataset_roles,
                "strategies": tuple(
                    {
                        "model_member_id": model_id,
                        "strategy_member_id": strategy_id,
                        "strategy_variant_key": item.strategy_variant_key,
                        "strategy_preset_key": item.strategy_preset_key,
                        "schedules": _canonical_schedule_keys(set(item.schedules)),
                        "research_mode": item.research_mode,
                        "defense_variant_key": item.defense_variant_key,
                        **(
                            {"market_timing": asdict(item.timing)}
                            if item.timing is not None
                            else {}
                        ),
                    }
                    for item, model_id, strategy_id in canonical_strategies
                ),
            }
        )
        return _ResolvedDraft(
            pool=pool,
            market_execution_environment_key=market_environment.environment_key,
            asset_selection_mode=selection.asset_selection.mode,
            selected_security_sids=selected_security_sids,
            factor_definition_ids=canonical_factor_ids,
            signal_views=signal_views,
            model_requests=canonical_model_requests,
            strategies=canonical_strategies,
            schedule_keys=_canonical_schedule_keys(schedule_keys),
            history_dataset_roles=history_dataset_roles,
            result_dataset_roles=result_dataset_roles,
            selection_fingerprint=selection_fingerprint,
        )

    def _window_choices(self, resolved: _ResolvedDraft) -> tuple[ExperimentWindowChoice, ...]:
        policy = current_research_method_registry().experiment_window_policy
        coverage = _configuration_dataset_coverage(
            resolved.pool,
            history_roles=resolved.history_dataset_roles,
            result_roles=resolved.result_dataset_roles,
        )
        coverage = _refine_coverage_for_benchmark_subject(
            self._asset_pools,
            resolved.pool,
            market_environment_key=resolved.market_execution_environment_key,
            data_root=self._data_root,
            coverage=coverage,
        )
        sessions = _pool_sessions(
            self._asset_pools,
            resolved.pool,
            data_root=self._data_root,
            visible=frozenset(resolved.selected_security_sids),
            coverage_start=coverage.history_start,
            coverage_end=coverage.common_end,
        )
        factor_registry = load_factor_registry()
        definitions = {item.definition_id: item for item in factor_registry.definitions}
        maximum_factor_history = max(
            definitions[key].history.input_history_sessions
            for key in resolved.factor_definition_ids
        )
        supervised_history = max(
            (_model_readiness_sessions(item) for item in resolved.model_requests),
            default=0,
        )
        minimum_population = _minimum_strategy_population(resolved)
        quality_floor = policy.quality_floor
        member_coverage_floor = (
            float(quality_floor.historical_membership_population_floor_ratio)
            if resolved.pool.membership_mode in {"historical_membership", "reconstructed", "pit"}
            else 0.0
        )
        factor_coverage_floor = float(quality_floor.minimum_factor_coverage_ratio)
        try:
            if resolved.asset_selection_mode == "all_pool":
                eligibility = build_dynamic_pool_eligibility(
                    resolved.pool,
                    sessions=sessions,
                    security_sids=resolved.selected_security_sids,
                    factor_history_sessions=maximum_factor_history,
                    model_readiness_sessions=supervised_history,
                    minimum_strategy_population=minimum_population,
                    minimum_member_coverage_ratio=member_coverage_floor,
                    minimum_factor_coverage_ratio=factor_coverage_floor,
                )
            else:
                eligibility = build_strict_subset_eligibility(
                    resolved.pool,
                    sessions=sessions,
                    security_sids=resolved.selected_security_sids,
                    factor_history_sessions=maximum_factor_history,
                    model_readiness_sessions=supervised_history,
                    minimum_strategy_population=minimum_population,
                    minimum_factor_coverage_ratio=factor_coverage_floor,
                )
        except AssetEligibilityError as error:
            raise ExperimentCompilationError(str(error)) from error
        expected_algorithm_key = (
            quality_floor.dynamic_pool_algorithm_key
            if resolved.asset_selection_mode == "all_pool"
            else quality_floor.strict_subset_algorithm_key
        )
        if eligibility.algorithm_key != expected_algorithm_key:
            raise ExperimentCompilationError(
                "experiment_asset_eligibility_algorithm_differs_from_contract"
            )
        candidate_indices = tuple(
            index
            for index, ready in enumerate(eligibility.start_qualified)
            if ready and sessions[index] >= coverage.result_start and index < len(sessions) - 1
        )
        if not candidate_indices:
            raise ExperimentCompilationError("experiment_window_has_no_complete_configuration")

        selected_indices = [candidate_indices[0]]
        observed_years = {sessions[candidate_indices[0]].year}
        for index in candidate_indices[1:]:
            year = sessions[index].year
            if year not in observed_years:
                selected_indices.append(index)
                observed_years.add(year)
        keyed_indices: list[tuple[str, int]] = [("earliest_complete", selected_indices[0])]
        keyed_indices.extend(
            (f"year_{sessions[index].year}", index) for index in selected_indices[1:]
        )
        default_key = "earliest_complete"
        choices: list[ExperimentWindowChoice] = []
        for choice_key, requested_start_index in keyed_indices:
            choice = _build_window_choice(
                resolved,
                sessions=sessions,
                eligibility=eligibility,
                requested_start_index=requested_start_index,
                factor_history=maximum_factor_history,
                model_history=supervised_history,
                coverage=coverage,
                policy_key=policy.policy_key,
                choice_key=choice_key,
                is_default=choice_key == default_key,
            )
            if choice is not None:
                choices.append(choice)
        if not choices:
            raise ExperimentCompilationError("experiment_window_has_no_executable_schedule")
        if not any(item.is_default for item in choices):
            first = choices[0]
            choices[0] = replace(first, is_default=True)
        return tuple(choices)

    def _branches(
        self,
        resolved: _ResolvedDraft,
        *,
        window: ResolvedRunWindow,
    ) -> tuple[ExperimentBranchRequest, ...]:
        policy = current_research_method_registry().backtest_policy
        cost_keys = (
            policy.primary_cost_profile_key,
            *policy.required_sensitivity_profile_keys,
        )
        branches: list[ExperimentBranchRequest] = []
        for item, model_member_id, strategy_member_id in resolved.strategies:
            for schedule_key in _canonical_schedule_keys(set(item.schedules)):
                for cost_profile_key in cost_keys:
                    identity = {
                        "selection_fingerprint": resolved.selection_fingerprint,
                        "window": window.identity_document(),
                        "model_member_id": model_member_id,
                        "strategy_member_id": strategy_member_id,
                        "schedule_key": schedule_key,
                        "cost_profile_key": cost_profile_key,
                    }
                    branches.append(
                        ExperimentBranchRequest(
                            cell_request_id=uuid.uuid5(
                                uuid.NAMESPACE_URL,
                                "migratorybird:v0.24:experiment-cell-request:"
                                f"{sha256_hexdigest(identity)}",
                            ),
                            model_member_id=model_member_id,
                            strategy_member_id=strategy_member_id,
                            schedule_key=schedule_key,
                            strategy_variant_key=item.strategy_variant_key,
                            strategy_preset_key=item.strategy_preset_key,
                            research_mode=item.research_mode,
                            cost_profile_key=cost_profile_key,
                            defense_variant_key=item.defense_variant_key,
                        )
                    )
        return tuple(branches)


def _resolve_asset_selection(
    pool: ResolvedAssetPool,
    *,
    selection: DraftAssetSelection,
) -> tuple[uuid.UUID, ...]:
    canonical = tuple(sorted(set(selection.security_sids), key=str))
    if canonical != selection.security_sids:
        raise ExperimentCompilationError("experiment_selected_security_ids_are_not_canonical")
    if selection.mode == "all_pool":
        if canonical:
            raise ExperimentCompilationError("experiment_all_pool_selection_repeats_ids")
        values = pool.available_security_sids
    elif selection.mode == "subset":
        if not canonical:
            raise ExperimentCompilationError("experiment_asset_subset_is_empty")
        if not set(canonical).issubset(pool.available_security_sids):
            raise ExperimentCompilationError("experiment_asset_subset_escapes_asset_pool")
        values = frozenset(canonical)
    else:
        raise ExperimentCompilationError("experiment_asset_selection_mode_is_unknown")
    if not values:
        raise ExperimentCompilationError("experiment_asset_selection_is_empty")
    return tuple(sorted(values, key=str))


def _minimum_strategy_population(resolved: _ResolvedDraft) -> int:
    registry = current_research_method_registry()
    strategies = {item.variant_key: item for item in registry.strategies}
    presets = {
        (item.strategy_variant_key, item.preset_key): item for item in registry.strategy_presets
    }
    minimum = 1
    for selection, _model_id, _strategy_id in resolved.strategies:
        preset = presets[(selection.strategy_variant_key, selection.strategy_preset_key)]
        target_k = preset.parameters.get("target_k")
        if isinstance(target_k, bool) or not isinstance(target_k, int) or target_k < 1:
            raise ExperimentCompilationError("experiment_strategy_target_k_is_invalid")
        required = required_strategy_population(
            strategies[selection.strategy_variant_key],
            target_k=target_k,
            formal=selection.research_mode == "formal",
        )
        minimum = max(minimum, required)
    return minimum


def _build_window_choice(
    resolved: _ResolvedDraft,
    *,
    sessions: tuple[date, ...],
    eligibility: AssetEligibilityTimeline,
    requested_start_index: int,
    factor_history: int,
    model_history: int,
    coverage: _ConfigurationDatasetCoverage,
    policy_key: str,
    choice_key: str,
    is_default: bool,
) -> ExperimentWindowChoice | None:
    input_index = requested_start_index - factor_history - model_history
    factor_index = requested_start_index - model_history
    if input_index < 0 or factor_index < 0:
        return None
    scheduled = {
        key: tuple(
            value
            for value in _sample_decisions(sessions, schedule_key=key)
            if sessions[requested_start_index] <= value < sessions[-1]
        )
        for key in resolved.schedule_keys
    }
    if any(not values for values in scheduled.values()):
        return None
    session_index = {value: index for index, value in enumerate(sessions)}
    ordered_decisions = tuple(sorted({value for values in scheduled.values() for value in values}))
    first_invalid = next(
        (
            value
            for value in ordered_decisions
            if not eligibility.decision_qualified[session_index[value]]
        ),
        None,
    )
    result_end_index = (
        len(sessions) - 1 if first_invalid is None else session_index[first_invalid] - 1
    )
    valid_by_schedule = {
        key: tuple(
            value
            for value in values
            if session_index[value] < result_end_index
            and eligibility.decision_qualified[session_index[value]]
        )
        for key, values in scheduled.items()
    }
    if any(not values for values in valid_by_schedule.values()):
        return None
    first_decision = min(values[0] for values in valid_by_schedule.values())
    last_decision = max(values[-1] for values in valid_by_schedule.values())
    first_decision_index = session_index[first_decision]
    last_decision_index = session_index[last_decision]
    if last_decision_index + 1 > result_end_index:
        return None
    window = ResolvedRunWindow(
        requested_start=sessions[requested_start_index],
        requested_end=sessions[result_end_index],
        input_history_start=sessions[input_index],
        first_factor_ready_session=sessions[factor_index],
        first_model_prediction_session=sessions[requested_start_index],
        first_decision_session=first_decision,
        first_execution_session=sessions[first_decision_index + 1],
        last_valid_decision_session=last_decision,
        last_valid_execution_session=sessions[last_decision_index + 1],
        result_end_session=sessions[result_end_index],
    )
    required_start_population = eligibility.required_start_population(requested_start_index)
    expected_member_start_population = (
        eligibility.expected_member_counts[requested_start_index]
        if eligibility.algorithm_key == "dynamic_time_local_pool_v1"
        else None
    )
    choice_id = sha256_hexdigest(
        {
            "schema": "migratory_bird.experiment_window_choice.v0.24",
            "policy_key": policy_key,
            "policy_choice_key": choice_key,
            "selection_fingerprint": resolved.selection_fingerprint,
            "asset_pool_revision_id": resolved.pool.asset_pool_revision_id,
            "asset_pool_release_fingerprint": resolved.pool.release_fingerprint,
            "eligibility_algorithm_key": eligibility.algorithm_key,
            "minimum_member_coverage_ratio": eligibility.minimum_member_coverage_ratio,
            "minimum_factor_coverage_ratio": eligibility.minimum_factor_coverage_ratio,
            "required_start_population": required_start_population,
            "history_dataset_roles": coverage.history_roles,
            "result_dataset_roles": coverage.result_roles,
            "history_coverage_start": coverage.history_start,
            "result_coverage_start": coverage.result_start,
            "configuration_coverage_end": coverage.common_end,
            "window": window.identity_document(),
        }
    )
    label = (
        f"Earliest complete configuration · {window.requested_start.isoformat()}"
        if choice_key == "earliest_complete"
        else f"{window.requested_start.year} start"
    )
    return ExperimentWindowChoice(
        choice_id=choice_id,
        policy_choice_key=choice_key,
        label=f"{label} · through {window.requested_end.isoformat()}",
        is_default=is_default,
        asset_pool_revision_id=resolved.pool.asset_pool_revision_id,
        asset_pool_release_fingerprint=resolved.pool.release_fingerprint,
        asset_selection_mode=resolved.asset_selection_mode,
        eligibility_algorithm_key=eligibility.algorithm_key,
        selected_security_count=eligibility.selected_security_count,
        required_factor_history_sessions=factor_history,
        required_model_readiness_sessions=model_history,
        minimum_strategy_population=eligibility.minimum_strategy_population,
        required_start_population=required_start_population,
        active_start_population=eligibility.active_counts[requested_start_index],
        factor_ready_start_population=eligibility.factor_ready_counts[requested_start_index],
        expected_member_start_population=expected_member_start_population,
        minimum_member_coverage_ratio=eligibility.minimum_member_coverage_ratio,
        minimum_factor_coverage_ratio=eligibility.minimum_factor_coverage_ratio,
        history_dataset_roles=coverage.history_roles,
        result_dataset_roles=coverage.result_roles,
        history_coverage_start=coverage.history_start,
        result_coverage_start=coverage.result_start,
        configuration_coverage_end=coverage.common_end,
        window=window,
    )


def _validate_selection_shape(selection: ExperimentDraftSelection) -> None:
    if selection.profile not in {"research_backtest", "production_current"}:
        raise ExperimentCompilationError("experiment_profile_is_unknown")
    if not selection.activation_channel.strip():
        raise ExperimentCompilationError("experiment_activation_channel_is_blank")
    if not selection.signals or not selection.models or not selection.strategies:
        raise ExperimentCompilationError("experiment_draft_has_an_empty_stage")
    for kind, values in (
        ("signal", selection.signals),
        ("model", selection.models),
        ("strategy", selection.strategies),
    ):
        keys = tuple(item.selection_key for item in values)
        if len(keys) != len(set(keys)):
            raise ExperimentCompilationError(f"experiment_{kind}_selection_keys_are_duplicated")
        for key in keys:
            if not _valid_selection_key(key):
                raise ExperimentCompilationError(
                    f"experiment_{kind}_selection_key_is_invalid: expected "
                    f"{_SELECTION_KEY_PATTERN_DESCRIPTION}"
                )
    signal_keys = {item.selection_key for item in selection.signals}
    referenced_signals = {
        key for item in selection.models for key in item.ordered_signal_selection_keys
    }
    if referenced_signals != signal_keys:
        raise ExperimentCompilationError("experiment_model_signal_references_are_not_exact")
    model_keys = {item.selection_key for item in selection.models}
    referenced_models = {item.model_selection_key for item in selection.strategies}
    if referenced_models != model_keys:
        raise ExperimentCompilationError("experiment_strategy_model_references_are_not_exact")
    if any(not item.transforms for item in selection.signals):
        raise ExperimentCompilationError("experiment_signal_has_no_transform")
    if any(not item.ordered_signal_selection_keys for item in selection.models):
        raise ExperimentCompilationError("experiment_model_has_no_signal_inputs")
    if any(not item.schedules for item in selection.strategies):
        raise ExperimentCompilationError("experiment_strategy_has_no_schedule")
    if any(len(item.schedules) != len(set(item.schedules)) for item in selection.strategies):
        raise ExperimentCompilationError("experiment_strategy_schedules_are_duplicated")


def _valid_selection_key(value: str) -> bool:
    return (
        bool(value)
        and len(value) <= 80
        and value[0].isalnum()
        and all(character.isalnum() or character in "._-" for character in value)
    )


def _validate_model_axes(
    item: DraftModelSelection,
    *,
    definition: ModelDefinitionSeed,
) -> None:
    minimum = definition.minimum_inputs
    maximum = definition.maximum_inputs
    execution_mode = definition.execution_mode
    target_keys = set(definition.target_keys)
    training_keys = set(definition.training_preset_keys)
    count = len(item.ordered_signal_selection_keys)
    if not minimum <= count <= maximum:
        raise ExperimentCompilationError("experiment_model_input_count_is_outside_contract")
    if len(set(item.ordered_signal_selection_keys)) != count:
        raise ExperimentCompilationError("experiment_model_signal_inputs_are_duplicated")
    if execution_mode == "deterministic":
        if item.target_key is not None or item.training_preset_key is not None:
            raise ExperimentCompilationError("experiment_deterministic_model_has_training_axes")
    elif item.target_key not in target_keys or item.training_preset_key not in training_keys:
        raise ExperimentCompilationError("experiment_supervised_model_axes_are_not_contract_bound")
    if item.family_key == "hierarchical_weighted_mean":
        invalid_dimensions = len(item.dimension_keys) != count or any(
            not value.strip() for value in item.dimension_keys
        )
        if invalid_dimensions:
            raise ExperimentCompilationError("experiment_hierarchical_model_dimensions_are_invalid")
    elif item.dimension_keys:
        raise ExperimentCompilationError("experiment_model_dimensions_are_not_supported")


def _required_dataset_roles(
    pool: ResolvedAssetPool,
    *,
    market_environment_key: str,
    definition_ids: tuple[str, ...],
    defense_variant_keys: tuple[str, ...],
    include_reserve_accrual: bool = True,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    factor_registry = load_factor_registry()
    method_registry = current_research_method_registry()
    environment = method_registry.market_environment(market_environment_key)
    definitions = {item.definition_id: item for item in factor_registry.definitions}
    bindings_by_key = {
        item.input_key: item for item in factor_registry.input_contract.input_bindings
    }
    factor_roles: set[str] = set()
    for definition_id in definition_ids:
        definition = definitions.get(definition_id)
        if definition is None:
            raise ExperimentCompilationError(f"experiment_factor_is_unknown:{definition_id}")
        for key in _expanded_field_keys(
            definition,
            factor_registry.input_contract.derived_inputs,
        ):
            binding = bindings_by_key.get(key)
            if binding is None:
                raise ExperimentCompilationError(
                    f"experiment_factor_input_is_not_bound:{definition_id}:{key}"
                )
            if (
                binding.dataset_role == environment.benchmark_dataset_role
                and binding.subject_security_key is not None
                and binding.subject_security_key != environment.benchmark_subject_security_key
            ):
                raise ExperimentCompilationError(
                    "experiment_fixed_reference_is_not_bound_to_asset_pool:"
                    f"{definition_id}:{key}:{binding.subject_security_key}"
                )
            factor_roles.add(binding.dataset_role)
    history_roles = {
        environment.calendar_dataset_role,
        environment.valuation_dataset_role,
        *factor_roles,
    }
    result_roles = {
        environment.benchmark_dataset_role,
        environment.calendar_dataset_role,
        environment.valuation_dataset_role,
    }
    if include_reserve_accrual:
        for defense_variant_key in defense_variant_keys:
            result_roles.add(
                method_registry.defense_allocation(
                    defense_variant_key
                ).reserve_balance.accrual_policy.dataset_role
            )
    required_roles = history_roles | result_roles
    available = {item.dataset_role for item in pool.bindings}
    missing = sorted(required_roles - available)
    if missing:
        raise ExperimentCompilationError(f"experiment_asset_pool_lacks_required_roles:{missing}")
    return tuple(sorted(history_roles)), tuple(sorted(result_roles))


def _configuration_dataset_coverage(
    pool: ResolvedAssetPool,
    *,
    history_roles: tuple[str, ...],
    result_roles: tuple[str, ...],
) -> _ConfigurationDatasetCoverage:
    history_bindings = tuple(pool.binding(role) for role in history_roles)
    result_bindings = tuple(pool.binding(role) for role in result_roles)
    all_bindings = history_bindings + tuple(
        item for item in result_bindings if item.dataset_role not in history_roles
    )
    history_start = max(
        pool.coverage_start,
        *(item.coverage_start for item in history_bindings),
    )
    result_start = max(
        pool.coverage_start,
        *(item.coverage_start for item in result_bindings),
    )
    common_end = min(
        pool.coverage_end,
        *(item.coverage_end for item in all_bindings),
    )
    if max(history_start, result_start) >= common_end:
        raise ExperimentCompilationError(
            "experiment_configuration_dataset_coverage_has_no_common_window"
        )
    return _ConfigurationDatasetCoverage(
        history_roles=history_roles,
        result_roles=result_roles,
        history_start=history_start,
        result_start=result_start,
        common_end=common_end,
    )


def _refine_coverage_for_benchmark_subject(
    boundary: _AssetPoolBoundary,
    pool: ResolvedAssetPool,
    *,
    market_environment_key: str,
    data_root: Path,
    coverage: _ConfigurationDatasetCoverage,
) -> _ConfigurationDatasetCoverage:
    """Use the configured benchmark's actual prices, not its container Dataset bounds."""

    environment = current_research_method_registry().market_environment(market_environment_key)
    benchmark_key = environment.benchmark_subject_security_key
    if benchmark_key is None:
        raise ExperimentCompilationError(
            "experiment_environment_benchmark_subject_is_not_configured"
        )
    try:
        benchmark = boundary.load_dataset(
            pool,
            role=environment.benchmark_dataset_role,
            data_root=data_root,
            enforce_asset_state=False,
            start=coverage.result_start,
            end=coverage.common_end,
            columns=("session_date", "close_adj"),
            reference_security_key=benchmark_key,
        )
    except ValueError as error:
        raise ExperimentCompilationError(
            "experiment_benchmark_subject_has_no_usable_coverage"
        ) from error
    if not {"session_date", "close_adj"}.issubset(benchmark.columns):
        raise ExperimentCompilationError("experiment_benchmark_subject_lacks_price_coordinates")
    sessions = pd.to_datetime(benchmark["session_date"], errors="coerce").dt.date
    closes = pd.to_numeric(benchmark["close_adj"], errors="coerce")
    usable = sessions.loc[closes.notna() & closes.gt(0)]
    if usable.empty:
        raise ExperimentCompilationError("experiment_benchmark_subject_has_no_usable_coverage")
    result_start = max(coverage.result_start, min(usable))
    common_end = min(coverage.common_end, max(usable))
    if max(coverage.history_start, result_start) >= common_end:
        raise ExperimentCompilationError(
            "experiment_configuration_dataset_coverage_has_no_common_window"
        )
    return replace(
        coverage,
        result_start=result_start,
        common_end=common_end,
    )


def _expanded_field_keys(
    definition: FactorDefinition,
    derived_items: tuple[DerivedInputSpec, ...],
) -> set[str]:
    result = set(definition_field_keys(definition))
    derived = {item.derived_key: item for item in derived_items}
    pending = list(result & set(derived))
    while pending:
        key = pending.pop()
        expression = derived[key].expression
        discovered = _expression_field_keys(expression)
        fresh = discovered - result
        result.update(fresh)
        pending.extend(fresh & set(derived))
    return result - set(derived)


def _expression_field_keys(node: ExpressionNode) -> set[str]:
    values: set[str] = set()
    if node.op == "Field":
        key = node.params.get("field_key")
        if isinstance(key, str):
            values.add(key)
    for child in node.args:
        values.update(_expression_field_keys(child))
    return values


def _pool_sessions(
    boundary: _AssetPoolBoundary,
    pool: ResolvedAssetPool,
    *,
    data_root: Path,
    visible: frozenset[uuid.UUID],
    coverage_start: date,
    coverage_end: date,
) -> tuple[date, ...]:
    frame = boundary.load_dataset(
        pool,
        role="calendar",
        data_root=data_root,
        enforce_asset_state=True,
    )
    required = {"calendar_key", "session_date"}
    if not required.issubset(frame.columns):
        raise ExperimentCompilationError("experiment_window_calendar_schema_is_incomplete")
    calendar_keys = {
        item.calendar_key
        for item in pool.asset_states
        if item.population_available and item.security_sid in visible
    }
    local = frame.loc[frame["calendar_key"].astype(str).isin(calendar_keys), list(required)].copy()
    local["session_date"] = pd.to_datetime(local["session_date"], errors="raise").dt.date
    if local.duplicated(["calendar_key", "session_date"]).any():
        raise ExperimentCompilationError("experiment_window_calendar_has_duplicates")
    grouped = local.groupby("session_date", sort=True)
    sessions = tuple(
        session
        for session, rows in grouped
        if set(rows["calendar_key"].astype(str)) == calendar_keys
        and coverage_start <= session <= coverage_end
    )
    if len(sessions) < 2:
        raise ExperimentCompilationError("experiment_window_calendar_has_insufficient_sessions")
    return sessions


def _model_readiness_sessions(request: ModelRunRequest) -> int:
    if request.target_key is None:
        return 0
    registry = current_research_method_registry()
    target = next(item for item in registry.targets if item.target_key == request.target_key)
    horizon = target.semantics.get("horizon_sessions")
    if isinstance(horizon, bool) or not isinstance(horizon, int):
        raise ExperimentCompilationError("experiment_target_horizon_is_invalid")
    preset = registry.training_preset(request.family_key, request.training_preset_key or "")
    fold_key = str(preset.semantics.get("fold_policy_key"))
    fold = next(
        (item for item in registry.fold_policies if item.fold_policy_key == fold_key),
        None,
    )
    if fold is None:
        raise ExperimentCompilationError("experiment_model_fold_policy_is_unknown")
    # The first strict-OOF fold needs mature labels for both the training and
    # validation groups.  Each forward target matures at horizon + 1 sessions.
    return fold.minimum_train_groups + fold.validation_groups + (2 * horizon)


def _sample_decisions(
    sessions: tuple[date, ...],
    *,
    schedule_key: ScheduleKey,
) -> tuple[date, ...]:
    grouped: dict[tuple[int, int], date] = {}
    for session in sessions:
        if schedule_key == "weekly":
            iso = session.isocalendar()
            key = (iso.year, iso.week)
        else:
            key = (session.year, session.month)
        grouped[key] = session
    return tuple(grouped[key] for key in sorted(grouped))


def _canonical_schedule_keys(values: set[ScheduleKey]) -> tuple[ScheduleKey, ...]:
    return tuple(key for key in ("weekly", "monthly") if key in values)


__all__ = [
    "DraftAssetSelection",
    "DraftModelSelection",
    "DraftSignalSelection",
    "DraftStrategySelection",
    "ExperimentCompilation",
    "ExperimentCompilationError",
    "ExperimentCompiler",
    "ExperimentDraftSelection",
    "ExperimentWindowChoice",
]
