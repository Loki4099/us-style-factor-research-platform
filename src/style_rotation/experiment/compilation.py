"""Compile a browser-session research draft into one server-owned v0.24 plan.

The browser is allowed to describe research choices, but it never supplies a
resolved date window, Dataset identity, Asset Pool revision, runtime member ID,
or transaction-cost branch.  Those identities are derived here from the
currently activated, quality-passed Asset Pool and the frozen v0.24 registries.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal, Protocol

import pandas as pd
from sqlalchemy import Engine

from style_rotation.catalog.research_methods import (
    ModelDefinitionSeed,
    current_research_method_registry,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import (
    AssetPoolService,
    ResolvedAssetPool,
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
from style_rotation.strategy.defense import DEFENSE_VARIANT_KEY, SOURCE_FACTOR_DEFINITION_ID
from style_rotation.strategy.runtime import DefenseVariantKey, ResearchMode

ScheduleKey = Literal["weekly", "monthly"]

_SELECTION_KEY_PATTERN_DESCRIPTION = "letters, digits, dot, underscore, and hyphen"
_REFERENCE_ROLE_BY_PREFIX = {
    "SPY.": "benchmark_market",
    "RSP.": "equal_weight_benchmark",
    "vix.": "implied_volatility",
    "dgs10.": "treasury_10y",
    "dgs2.": "treasury_2y",
    "dgs3mo.": "treasury_3mo",
}
_CORE_ROLES = frozenset({"benchmark_market", "calendar", "valuation_market"})


class ExperimentCompilationError(ValueError):
    """A browser draft cannot be resolved into one legal v0.24 experiment."""


class _AssetPoolBoundary(Protocol):
    def resolve(
        self,
        *,
        profile: Literal["research_backtest"],
        activation_channel: str,
        asset_pool_revision_id: uuid.UUID | None = None,
    ) -> ResolvedAssetPool: ...

    def load_dataset(
        self,
        pool: ResolvedAssetPool,
        *,
        role: str,
        data_root: Path,
        enforce_eligibility: bool = True,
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
class DraftStrategySelection:
    selection_key: str
    model_selection_key: str
    strategy_variant_key: str
    strategy_preset_key: str
    schedules: tuple[ScheduleKey, ...]
    research_mode: ResearchMode
    defense_variant_key: DefenseVariantKey = "none"


@dataclass(frozen=True, slots=True)
class ExperimentDraftSelection:
    """The complete non-persistent, high-level draft accepted from a browser."""

    activation_channel: str
    signals: tuple[DraftSignalSelection, ...]
    models: tuple[DraftModelSelection, ...]
    strategies: tuple[DraftStrategySelection, ...]
    profile: Literal["research_backtest"] = "research_backtest"


@dataclass(frozen=True, slots=True)
class ExperimentWindowChoice:
    choice_id: str
    policy_choice_key: Literal["full_cycle_2007"]
    label: str
    is_default: bool
    asset_pool_revision_id: uuid.UUID
    asset_pool_release_fingerprint: str
    window: ResolvedRunWindow


@dataclass(frozen=True, slots=True)
class ExperimentCompilation:
    compiled_experiment_id: uuid.UUID
    plan_fingerprint: str
    compiled_at: datetime
    window_choice_id: str
    asset_pool_revision_id: uuid.UUID
    signal_count: int
    model_count: int
    branch_count: int
    schedule_keys: tuple[ScheduleKey, ...]


@dataclass(frozen=True, slots=True)
class _ResolvedDraft:
    pool: ResolvedAssetPool
    factor_definition_ids: tuple[str, ...]
    signal_views: tuple[CompiledSignalView, ...]
    model_requests: tuple[ModelRunRequest, ...]
    strategies: tuple[tuple[DraftStrategySelection, str, str], ...]
    schedule_keys: tuple[ScheduleKey, ...]
    selection_fingerprint: str


class ExperimentCompiler:
    """Resolve legal choices and register one immutable server-owned plan."""

    def __init__(
        self,
        asset_pools: _AssetPoolBoundary,
        tasks: _PlanRegistrar,
        *,
        data_root: Path,
    ) -> None:
        self._asset_pools = asset_pools
        self._tasks = tasks
        self._data_root = data_root.resolve()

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
        return (self._window_choice(resolved),)

    def compile(
        self,
        selection: ExperimentDraftSelection,
        *,
        window_choice_id: str,
        actor_key: str,
    ) -> ExperimentCompilation:
        resolved = self._resolve_draft(selection)
        choice = self._window_choice(resolved)
        if choice.choice_id != window_choice_id:
            raise ExperimentCompilationError(
                "experiment_window_choice_is_invalid_or_stale"
            )
        branches = self._branches(resolved, window=choice.window)
        plan = ExperimentPlan(
            task_id=uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"migratorybird:v0.24:unsubmitted-plan:{resolved.selection_fingerprint}:{choice.choice_id}",
            ),
            run_context_request=RunContextRequest(
                profile="research_backtest",
                activation_channel=selection.activation_channel,
                asset_pool_revision_id=resolved.pool.asset_pool_revision_id,
                window=choice.window,
                factor_dataset_ids=(),
            ),
            factor_request=FactorMaterializationRequest(
                definition_ids=resolved.factor_definition_ids,
            ),
            signal_views=resolved.signal_views,
            model_requests=resolved.model_requests,
            branches=branches,
        )
        registered = self._tasks.register(plan, actor_key=actor_key)
        return ExperimentCompilation(
            compiled_experiment_id=registered.compiled_experiment_id,
            plan_fingerprint=registered.plan_fingerprint,
            compiled_at=registered.compiled_at,
            window_choice_id=choice.choice_id,
            asset_pool_revision_id=resolved.pool.asset_pool_revision_id,
            signal_count=len(resolved.signal_views),
            model_count=len(resolved.model_requests),
            branch_count=len(branches),
            schedule_keys=resolved.schedule_keys,
        )

    def _resolve_draft(self, selection: ExperimentDraftSelection) -> _ResolvedDraft:
        _validate_selection_shape(selection)
        pool = self._asset_pools.resolve(
            profile="research_backtest",
            activation_channel=selection.activation_channel,
        )
        asset_type = _pool_asset_type(pool)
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
        signal_views = tuple(
            sorted(signals_by_key.values(), key=lambda item: item.signal_view_id)
        )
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
            (item.strategy_variant_key, item.preset_key)
            for item in registry.strategy_presets
        }
        resolved_strategies: list[tuple[DraftStrategySelection, str, str]] = []
        schedule_keys: set[ScheduleKey] = set()
        for strategy_selection in selection.strategies:
            strategy_definition = strategy_definitions.get(
                strategy_selection.strategy_variant_key
            )
            if strategy_definition is None:
                raise ExperimentCompilationError(
                    "experiment_strategy_is_unknown:"
                    f"{strategy_selection.strategy_variant_key}"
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
            _validate_strategy_asset_type(
                strategy_selection.strategy_variant_key,
                asset_type=asset_type,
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
            resolved_strategies.append(
                (strategy_selection, model_member_id, strategy_member_id)
            )
        if len({item[2] for item in resolved_strategies}) != len(resolved_strategies):
            raise ExperimentCompilationError(
                "experiment_strategy_selections_are_semantically_duplicated"
            )
        canonical_strategies = tuple(
            sorted(resolved_strategies, key=lambda item: item[2])
        )

        factor_ids = {item.definition_id for item in selection.signals}
        defense_required = any(
            item.defense_variant_key == DEFENSE_VARIANT_KEY
            for item in selection.strategies
        )
        if defense_required:
            factor_ids.add(SOURCE_FACTOR_DEFINITION_ID)
        canonical_factor_ids = tuple(sorted(factor_ids))
        _require_factor_roles(
            pool,
            definition_ids=canonical_factor_ids,
            reserve_rate_required=defense_required,
        )
        selection_fingerprint = sha256_hexdigest(
            {
                "schema": "migratory_bird.browser_experiment_draft.v0.24",
                "activation_channel": selection.activation_channel,
                "asset_pool_revision_id": pool.asset_pool_revision_id,
                "asset_pool_release_fingerprint": pool.release_fingerprint,
                "signal_fingerprints": tuple(item.signal_fingerprint for item in signal_views),
                "model_requests": canonical_model_requests,
                "strategies": tuple(
                    {
                        "model_member_id": model_id,
                        "strategy_member_id": strategy_id,
                        "strategy_variant_key": item.strategy_variant_key,
                        "strategy_preset_key": item.strategy_preset_key,
                        "schedules": _canonical_schedule_keys(set(item.schedules)),
                        "research_mode": item.research_mode,
                        "defense_variant_key": item.defense_variant_key,
                    }
                    for item, model_id, strategy_id in canonical_strategies
                ),
            }
        )
        return _ResolvedDraft(
            pool=pool,
            factor_definition_ids=canonical_factor_ids,
            signal_views=signal_views,
            model_requests=canonical_model_requests,
            strategies=canonical_strategies,
            schedule_keys=_canonical_schedule_keys(schedule_keys),
            selection_fingerprint=selection_fingerprint,
        )

    def _window_choice(self, resolved: _ResolvedDraft) -> ExperimentWindowChoice:
        policy = current_research_method_registry().experiment_window_policy
        start_policy = policy.start_choices[0]
        sessions = _pool_sessions(
            self._asset_pools,
            resolved.pool,
            data_root=self._data_root,
        )
        try:
            requested_start_index = sessions.index(start_policy.requested_start)
        except ValueError as error:
            raise ExperimentCompilationError(
                "experiment_window_baseline_is_not_an_exact_pool_session"
            ) from error

        factor_registry = load_factor_registry()
        definitions = {item.definition_id: item for item in factor_registry.definitions}
        maximum_factor_history = max(
            definitions[key].history.required_history_sessions
            for key in resolved.factor_definition_ids
        )
        supervised_history = max(
            (_model_readiness_sessions(item) for item in resolved.model_requests),
            default=0,
        )
        required_prefix = maximum_factor_history + supervised_history
        input_index = max(0, requested_start_index - required_prefix)
        factor_index = input_index + maximum_factor_history
        prediction_index = factor_index + supervised_history
        if prediction_index >= len(sessions) - 1:
            raise ExperimentCompilationError("experiment_window_has_insufficient_model_history")

        decision_floor = max(start_policy.requested_start, sessions[prediction_index])
        candidates_by_schedule = {
            key: tuple(
                value
                for value in _sample_decisions(sessions, schedule_key=key)
                if decision_floor <= value < sessions[-1]
            )
            for key in resolved.schedule_keys
        }
        if any(not values for values in candidates_by_schedule.values()):
            raise ExperimentCompilationError("experiment_window_has_no_executable_schedule")
        first_decision = min(values[0] for values in candidates_by_schedule.values())
        first_decision_index = sessions.index(first_decision)
        window = ResolvedRunWindow(
            requested_start=start_policy.requested_start,
            requested_end=sessions[-1],
            input_history_start=sessions[input_index],
            first_factor_ready_session=sessions[factor_index],
            first_model_prediction_session=sessions[prediction_index],
            first_decision_session=first_decision,
            first_execution_session=sessions[first_decision_index + 1],
            last_valid_decision_session=sessions[-2],
            last_valid_execution_session=sessions[-1],
            result_end_session=sessions[-1],
        )
        choice_id = sha256_hexdigest(
            {
                "schema": "migratory_bird.experiment_window_choice.v0.24",
                "policy_key": policy.policy_key,
                "policy_choice_key": start_policy.choice_key,
                "selection_fingerprint": resolved.selection_fingerprint,
                "asset_pool_revision_id": resolved.pool.asset_pool_revision_id,
                "asset_pool_release_fingerprint": resolved.pool.release_fingerprint,
                "window": window.identity_document(),
            }
        )
        return ExperimentWindowChoice(
            choice_id=choice_id,
            policy_choice_key=start_policy.choice_key,
            label=f"{start_policy.label} · through {window.requested_end.isoformat()}",
            is_default=start_policy.choice_key == policy.default_choice_key,
            asset_pool_revision_id=resolved.pool.asset_pool_revision_id,
            asset_pool_release_fingerprint=resolved.pool.release_fingerprint,
            window=window,
        )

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


def _validate_selection_shape(selection: ExperimentDraftSelection) -> None:
    if selection.profile != "research_backtest":
        raise ExperimentCompilationError("experiment_profile_is_not_research_backtest")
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
    if any(
        len(item.schedules) != len(set(item.schedules))
        for item in selection.strategies
    ):
        raise ExperimentCompilationError("experiment_strategy_schedules_are_duplicated")


def _valid_selection_key(value: str) -> bool:
    return bool(value) and len(value) <= 80 and value[0].isalnum() and all(
        character.isalnum() or character in "._-" for character in value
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


def _pool_asset_type(pool: ResolvedAssetPool) -> AssetType:
    observed = {
        _normalized_asset_type(item.instrument_type)
        for item in pool.eligibility
        if item.eligible
    }
    observed.discard(None)
    if observed and observed <= {"stock", "adr"}:
        return "stock"
    if observed and observed <= {"etf", "etp"}:
        return "etf" if "etf" in observed else "etp"
    raise ExperimentCompilationError("experiment_asset_pool_has_mixed_or_unknown_asset_types")


def _normalized_asset_type(value: str) -> AssetType | None:
    normalized = value.casefold().replace("-", "_").replace(" ", "_").strip()
    if normalized in {"adr", "depositary_receipt"}:
        return "adr"
    if normalized in {"etf", "equity_etf", "exchange_traded_fund"}:
        return "etf"
    if normalized in {"etp", "exchange_traded_product"}:
        return "etp"
    if normalized in {"stock", "common_stock", "ordinary_share", "common_stock_or_adr"}:
        return "stock"
    return None


def _validate_strategy_asset_type(variant_key: str, *, asset_type: AssetType) -> None:
    if variant_key == "cross_section_rank_top_k_etf" and asset_type not in {"etf", "etp"}:
        raise ExperimentCompilationError("experiment_etf_strategy_requires_an_etf_asset_pool")
    if variant_key == "cross_section_rank_top_k_large_cap" and asset_type not in {"stock", "adr"}:
        raise ExperimentCompilationError(
            "experiment_large_cap_strategy_requires_a_stock_asset_pool"
        )


def _require_factor_roles(
    pool: ResolvedAssetPool,
    *,
    definition_ids: tuple[str, ...],
    reserve_rate_required: bool,
) -> None:
    registry = load_factor_registry()
    definitions = {item.definition_id: item for item in registry.definitions}
    required_roles = set(_CORE_ROLES)
    for definition_id in definition_ids:
        definition = definitions.get(definition_id)
        if definition is None:
            raise ExperimentCompilationError(f"experiment_factor_is_unknown:{definition_id}")
        for key in _expanded_field_keys(definition, registry.input_contract.derived_inputs):
            for prefix, role in _REFERENCE_ROLE_BY_PREFIX.items():
                if key.startswith(prefix):
                    required_roles.add(role)
                    break
    if reserve_rate_required:
        required_roles.add("treasury_3mo")
    available = {item.dataset_role for item in pool.bindings}
    missing = sorted(required_roles - available)
    if missing:
        raise ExperimentCompilationError(f"experiment_asset_pool_lacks_required_roles:{missing}")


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
) -> tuple[date, ...]:
    frame = boundary.load_dataset(
        pool,
        role="calendar",
        data_root=data_root,
        enforce_eligibility=True,
    )
    required = {"calendar_key", "session_date"}
    if not required.issubset(frame.columns):
        raise ExperimentCompilationError("experiment_window_calendar_schema_is_incomplete")
    calendar_keys = {item.calendar_key for item in pool.eligibility if item.eligible}
    local = frame.loc[frame["calendar_key"].astype(str).isin(calendar_keys), list(required)].copy()
    local["session_date"] = pd.to_datetime(local["session_date"], errors="raise").dt.date
    if local.duplicated(["calendar_key", "session_date"]).any():
        raise ExperimentCompilationError("experiment_window_calendar_has_duplicates")
    grouped = local.groupby("session_date", sort=True)
    sessions = tuple(
        session
        for session, rows in grouped
        if set(rows["calendar_key"].astype(str)) == calendar_keys
        and pool.coverage_start <= session <= pool.coverage_end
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
    "DraftModelSelection",
    "DraftSignalSelection",
    "DraftStrategySelection",
    "ExperimentCompilation",
    "ExperimentCompilationError",
    "ExperimentCompiler",
    "ExperimentDraftSelection",
    "ExperimentWindowChoice",
]
