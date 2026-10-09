"""One ephemeral v0.24 experiment pipeline and process-local task scheduler."""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Generic, Literal, Protocol, cast

from typing_extensions import TypeVar

from style_rotation.catalog.research_contract_types import MarketTimingMethodSeed
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.backtest_runtime import (
    BacktestRunRequest,
    BacktestRuntime,
    BacktestRuntimeResult,
)
from style_rotation.experiment.evaluation_runtime import (
    EvaluationRuntime,
    EvaluationRuntimeResult,
)
from style_rotation.experiment.run_context import (
    ResolvedRunContext,
    ResolvedRunInputs,
    RunContextRequest,
    RunContextService,
    RunInputLoadDiagnostic,
)
from style_rotation.experiment.schedule import (
    DecisionSchedule,
    DecisionScheduleService,
    ScheduleKey,
)
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationResult,
    FactorMaterializationService,
    load_factor_dataset,
)
from style_rotation.model.runtime import (
    ModelRunRequest,
    ModelRuntime,
    ModelRuntimeResult,
    PreparedModelRun,
)
from style_rotation.runtime.task_policy import submit_measured
from style_rotation.signal.materialization import (
    SignalMaterializationResult,
    SignalMaterializationService,
)
from style_rotation.signal.views import CompiledSignalView
from style_rotation.strategy.defense import (
    RelativeStrengthDefenseResult,
    build_relative_strength_defense,
)
from style_rotation.strategy.runtime import (
    DefenseVariantKey,
    ResearchMode,
    StrategyRunRequest,
    StrategyRuntime,
    StrategyRuntimeResult,
)
from style_rotation.strategy.timing_runtime import (
    MarketTimingOverlayResult,
    MarketTimingStream,
    build_market_timing_overlay,
)

LOGGER = logging.getLogger(__name__)

StageKey = Literal[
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
]
ProgressStatus = Literal["pending", "running", "completed", "failed", "cancelled"]
TaskStatus = Literal["queued", "running", "completed", "incomplete", "failed", "cancelled"]
AttemptStatus = Literal["running", "completed", "incomplete", "failed", "cancelled"]
FailureKind = Literal["contract_validation", "infrastructure", "runtime", "internal"]
EXPERIMENT_STAGE_ORDER: tuple[StageKey, ...] = (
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


class ExperimentRuntimeError(ValueError):
    """An experiment plan or its exact stage execution is invalid."""


class ExperimentCancelled(RuntimeError):
    """Raised only at a safe stage boundary after cancellation is requested."""


class ExperimentStageError(ExperimentRuntimeError):
    """Preserve the failed stage and original exception for task diagnostics."""

    def __init__(
        self,
        *,
        stage_key: StageKey,
        last_completed_stage: StageKey | None,
        run_context_id: str | None,
        cause: Exception,
    ) -> None:
        self.stage_key = stage_key
        self.last_completed_stage = last_completed_stage
        self.run_context_id = run_context_id
        self.cause = cause
        super().__init__(f"{type(cause).__name__}: {cause}; last_completed={last_completed_stage}")


@dataclass(frozen=True, slots=True)
class ExperimentBranchRequest:
    cell_request_id: uuid.UUID
    model_member_id: str
    strategy_member_id: str
    schedule_key: ScheduleKey
    strategy_variant_key: str
    strategy_preset_key: str
    research_mode: ResearchMode
    cost_profile_key: str
    defense_variant_key: DefenseVariantKey = "none"

    def __post_init__(self) -> None:
        values = (
            self.model_member_id,
            self.strategy_member_id,
            self.strategy_variant_key,
            self.strategy_preset_key,
            self.cost_profile_key,
        )
        if any(not value.strip() for value in values):
            raise ExperimentRuntimeError("experiment_branch_identity_is_blank")


@dataclass(frozen=True, slots=True)
class ExperimentTimingBinding:
    cell_request_id: uuid.UUID
    method: MarketTimingMethodSeed
    stream: MarketTimingStream

    @property
    def configuration_fingerprint(self) -> str:
        return sha256_hexdigest(
            {
                "method": self.method.model_dump(mode="json"),
                "stream_fingerprint": self.stream.fingerprint,
            }
        )


@dataclass(frozen=True, slots=True)
class ExperimentPlan:
    task_id: uuid.UUID
    run_context_request: RunContextRequest
    factor_request: FactorMaterializationRequest
    signal_views: tuple[CompiledSignalView, ...]
    model_requests: tuple[ModelRunRequest, ...]
    branches: tuple[ExperimentBranchRequest, ...]
    timing_bindings: tuple[ExperimentTimingBinding, ...] = ()

    def __post_init__(self) -> None:
        model_ids = tuple(item.model_member_id for item in self.model_requests)
        cell_ids = tuple(item.cell_request_id for item in self.branches)
        timing_by_cell = {item.cell_request_id: item for item in self.timing_bindings}
        if len(timing_by_cell) != len(self.timing_bindings):
            raise ExperimentRuntimeError("experiment_timing_bindings_are_duplicated")
        if not set(timing_by_cell) <= set(cell_ids):
            raise ExperimentRuntimeError("experiment_timing_references_unknown_cell")
        for branch in self.branches:
            timing = timing_by_cell.get(branch.cell_request_id)
            if timing is not None and (
                branch.defense_variant_key != "none" or timing.method.rule != timing.stream.rule
            ):
                raise ExperimentRuntimeError("experiment_timing_rule_or_defense_conflict")
        if not self.signal_views or not self.model_requests or not self.branches:
            raise ExperimentRuntimeError("experiment_plan_has_an_empty_stage")
        if len(model_ids) != len(set(model_ids)):
            raise ExperimentRuntimeError("experiment_plan_model_members_are_duplicated")
        if len(cell_ids) != len(set(cell_ids)):
            raise ExperimentRuntimeError("experiment_plan_cell_request_ids_are_duplicated")
        if not {item.model_member_id for item in self.branches}.issubset(model_ids):
            raise ExperimentRuntimeError("experiment_branch_references_unknown_model_member")
        policy = current_research_method_registry().backtest_policy
        known_costs = {item.profile_key for item in policy.cost_profiles}
        if not {item.cost_profile_key for item in self.branches}.issubset(known_costs):
            raise ExperimentRuntimeError("experiment_branch_references_unknown_cost_profile")
        required_costs = {
            policy.primary_cost_profile_key,
            *policy.required_sensitivity_profile_keys,
        }
        costs_by_cell: dict[tuple[object, ...], set[str]] = {}
        for branch in self.branches:
            cell = (
                branch.model_member_id,
                branch.strategy_member_id,
                branch.schedule_key,
                branch.strategy_variant_key,
                branch.strategy_preset_key,
                branch.research_mode,
                branch.defense_variant_key,
                (
                    timing_by_cell[branch.cell_request_id].configuration_fingerprint
                    if branch.cell_request_id in timing_by_cell
                    else None
                ),
            )
            costs_by_cell.setdefault(cell, set()).add(branch.cost_profile_key)
        if any(not required_costs.issubset(costs) for costs in costs_by_cell.values()):
            raise ExperimentRuntimeError("experiment_cell_lacks_required_cost_sensitivity")

    @property
    def fingerprint(self) -> str:
        identity = {
            "schema": "migratory_bird.experiment_plan.v0.24",
            "run_context_request": self.run_context_request,
            "factor_request": self.factor_request,
            "signal_view_fingerprints": tuple(
                item.signal_fingerprint for item in self.signal_views
            ),
            "model_requests": self.model_requests,
            "branches": self.branches,
        }
        if self.timing_bindings:
            identity["timing_configurations"] = tuple(
                sorted(
                    (str(item.cell_request_id), item.configuration_fingerprint)
                    for item in self.timing_bindings
                )
            )
        return sha256_hexdigest(identity)


@dataclass(frozen=True, slots=True)
class ExperimentProgressEvent:
    experiment_run_id: uuid.UUID | None
    stage_key: StageKey
    completed_units: int
    total_units: int
    status: ProgressStatus
    updated_at: datetime

    def __post_init__(self) -> None:
        if self.updated_at.tzinfo is None or self.updated_at.utcoffset() is None:
            raise ExperimentRuntimeError("experiment_progress_timestamp_is_naive")
        if self.completed_units < 0 or self.total_units < 1:
            raise ExperimentRuntimeError("experiment_progress_units_are_invalid")
        if self.completed_units > self.total_units:
            raise ExperimentRuntimeError("experiment_progress_exceeds_total")


@dataclass(frozen=True, slots=True)
class ExperimentCellResult:
    experiment_run_id: uuid.UUID
    strategy: StrategyRuntimeResult
    backtest: BacktestRuntimeResult
    evaluation: EvaluationRuntimeResult
    timing: MarketTimingOverlayResult | None = None


@dataclass(frozen=True, slots=True)
class ExperimentBranchFailure:
    cell_request_id: uuid.UUID
    experiment_run_id: uuid.UUID | None
    stage_key: StageKey
    blocked_stages: tuple[StageKey, ...]
    error_type: str
    summary: str
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class ResolvedExperimentBranch:
    request: ExperimentBranchRequest
    experiment_run_id: uuid.UUID
    experiment_run_fingerprint: str


@dataclass(frozen=True, slots=True)
class ExperimentPipelineResult:
    task_id: uuid.UUID
    plan_fingerprint: str
    context: ResolvedRunContext
    inputs: ResolvedRunInputs
    input_load_diagnostic: RunInputLoadDiagnostic
    factors: FactorMaterializationResult
    signals: SignalMaterializationResult
    models: tuple[ModelRuntimeResult, ...]
    schedules: tuple[DecisionSchedule, ...]
    cells: tuple[ExperimentCellResult, ...]
    branch_failures: tuple[ExperimentBranchFailure, ...] = ()

    @property
    def run_context_id(self) -> str:
        return self.context.run_context_id

    @property
    def promotion_allowed(self) -> bool:
        return bool(self.cells) and not self.branch_failures


@dataclass(frozen=True, slots=True)
class ExperimentStageDiagnostic:
    stage_key: StageKey
    status: ProgressStatus
    completed_units: int
    total_units: int
    started_at: datetime
    updated_at: datetime
    elapsed_seconds: float


@dataclass(frozen=True, slots=True)
class ExperimentTaskFailure:
    kind: FailureKind
    retryable: bool
    stage_key: StageKey | None
    last_completed_stage: StageKey | None
    run_context_id: str | None
    error_type: str
    summary: str
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class ExperimentTaskAttempt:
    attempt_number: int
    status: AttemptStatus
    started_at: datetime
    finished_at: datetime | None = None
    stages: tuple[ExperimentStageDiagnostic, ...] = ()
    failure: ExperimentTaskFailure | None = None


ProgressCallback = Callable[[ExperimentProgressEvent], None]
CancellationCheck = Callable[[], bool]


class ExperimentRuntime:
    """Own all orchestration; computational layers never launch one another."""

    def __init__(
        self,
        *,
        run_contexts: RunContextService,
        factors: FactorMaterializationService,
        signals: SignalMaterializationService,
        models: ModelRuntime | None = None,
        schedules: DecisionScheduleService | None = None,
        strategies: StrategyRuntime | None = None,
        backtests: BacktestRuntime | None = None,
        evaluations: EvaluationRuntime | None = None,
    ) -> None:
        if current_research_method_registry().run_pipeline.stage_order != EXPERIMENT_STAGE_ORDER:
            raise ExperimentRuntimeError("experiment_runtime_stage_order_differs_from_contract")
        self._run_contexts = run_contexts
        self._factors = factors
        self._signals = signals
        self._models = models or ModelRuntime()
        self._schedules = schedules or DecisionScheduleService()
        self._strategies = strategies or StrategyRuntime()
        self._backtests = backtests or BacktestRuntime()
        self._evaluations = evaluations or EvaluationRuntime()

    def evict_inputs(self, run_context_id: str) -> bool:
        """Release process-local state owned by one browser-session task."""

        strategy_evicted = self._strategies.evict_run_context(run_context_id)
        schedule_evicted = self._schedules.evict_run_context(run_context_id)
        model_evicted = self._models.evict_run_context(run_context_id)
        backtest_evicted = self._backtests.evict_run_context(run_context_id)
        evaluation_evicted = self._evaluations.evict_run_context(run_context_id)
        input_evicted = self._run_contexts.evict_required_inputs(run_context_id)
        return (
            strategy_evicted
            or schedule_evicted
            or model_evicted
            or backtest_evicted
            or evaluation_evicted
            or input_evicted
        )

    def run(
        self,
        plan: ExperimentPlan,
        *,
        on_progress: ProgressCallback | None = None,
        cancellation_requested: CancellationCheck | None = None,
    ) -> ExperimentPipelineResult:
        callback = on_progress or (lambda _: None)
        cancelled = cancellation_requested or (lambda: False)
        current_stage: StageKey = "resolve_inputs"
        completed_stage: StageKey | None = None
        run_context_id: str | None = None
        branch_failures: dict[uuid.UUID, ExperimentBranchFailure] = {}

        def fail_branch(
            branch: ExperimentBranchRequest,
            stage: StageKey,
            error: Exception,
            *,
            experiment_run_id: uuid.UUID | None = None,
        ) -> None:
            if branch.cell_request_id in branch_failures:
                return
            branch_failures[branch.cell_request_id] = ExperimentBranchFailure(
                cell_request_id=branch.cell_request_id,
                experiment_run_id=experiment_run_id,
                stage_key=stage,
                blocked_stages=_descendant_stages(stage),
                error_type=type(error).__name__,
                summary=f"{type(error).__name__}: {error}"[:1000],
                occurred_at=datetime.now(UTC),
            )

        def active(branch: ExperimentBranchRequest) -> bool:
            return branch.cell_request_id not in branch_failures

        def finish_branch_stage(stage: StageKey, total: int, failures_before: int) -> None:
            nonlocal completed_stage
            has_blocked_branch = any(
                stage in failure.blocked_stages for failure in branch_failures.values()
            )
            status: ProgressStatus = (
                "failed"
                if len(branch_failures) > failures_before or has_blocked_branch
                else "completed"
            )
            _emit(callback, None, stage, total, total, status)
            if status == "completed":
                completed_stage = stage

        try:
            _check_cancelled(cancelled)
            _emit(callback, None, current_stage, 0, 1, "running")
            context = self._run_contexts.resolve(plan.run_context_request)
            run_context_id = context.run_context_id
            input_total = len(context.dataset_bindings)
            if input_total != 1:
                _emit(callback, None, current_stage, 0, input_total, "running")

            def input_progress(completed: int, total: int) -> None:
                _check_cancelled(cancelled)
                _emit(callback, None, current_stage, completed, total, "running")

            input_load = self._run_contexts.load_required_inputs_with_diagnostic(
                context,
                on_progress=input_progress,
            )
            inputs = input_load.inputs
            _emit(callback, None, current_stage, input_total, input_total, "completed")
            completed_stage = current_stage

            current_stage = "resolve_window"
            _check_cancelled(cancelled)
            _emit(callback, None, current_stage, 0, 1, "running")
            if context.window != plan.run_context_request.window:
                raise ExperimentRuntimeError("experiment_resolved_window_differs_from_request")
            _emit(callback, None, current_stage, 1, 1, "completed")
            completed_stage = current_stage

            current_stage = "resolve_or_materialize_factors"
            _check_cancelled(cancelled)
            _emit(callback, None, current_stage, 0, 1, "running")
            required_factor_ids = set(plan.factor_request.definition_ids)
            defense_variant_keys = tuple(
                sorted(
                    {
                        item.defense_variant_key
                        for item in plan.branches
                        if item.defense_variant_key != "none"
                    }
                )
            )
            required_factor_ids.update(
                current_research_method_registry().defense_source_factor_definition_id(variant_key)
                for variant_key in defense_variant_keys
            )
            factor_request = replace(
                plan.factor_request,
                definition_ids=tuple(sorted(required_factor_ids)),
            )
            factor_result = self._factors.materialize(inputs, factor_request)
            bound_inputs = inputs.bind_factor_context(factor_result.context)
            _emit(callback, None, current_stage, 1, 1, "completed")
            completed_stage = current_stage

            current_stage = "materialize_signals"
            _check_cancelled(cancelled)
            _emit(callback, None, current_stage, 0, 1, "running")
            signal_result = self._signals.materialize(
                factor_result,
                signal_views=plan.signal_views,
            )
            _emit(callback, None, current_stage, 1, 1, "completed")
            completed_stage = current_stage

            current_stage = "assemble_training_context"
            _check_cancelled(cancelled)
            model_total = len(plan.model_requests)
            _emit(callback, None, current_stage, 0, model_total, "running")
            failures_before = len(branch_failures)
            prepared_models: list[PreparedModelRun] = []
            for ordinal, request in enumerate(plan.model_requests, start=1):
                _check_cancelled(cancelled)
                try:
                    prepared_models.append(
                        self._models.prepare(bound_inputs, signal_result, request)
                    )
                except Exception as error:
                    for branch in plan.branches:
                        if branch.model_member_id == request.model_member_id:
                            fail_branch(branch, current_stage, error)
                _emit(callback, None, current_stage, ordinal, model_total, "running")
            finish_branch_stage(current_stage, model_total, failures_before)

            current_stage = "train_and_score_daily_model"
            _check_cancelled(cancelled)
            _emit(callback, None, current_stage, 0, model_total, "running")
            failures_before = len(branch_failures)
            model_results: list[ModelRuntimeResult] = []
            for ordinal, prepared in enumerate(prepared_models, start=1):
                _check_cancelled(cancelled)
                try:
                    model_results.append(self._models.run_prepared(signal_result, prepared))
                except Exception as error:
                    for branch in plan.branches:
                        if branch.model_member_id == prepared.request.model_member_id:
                            fail_branch(branch, current_stage, error)
                _emit(callback, None, current_stage, ordinal, model_total, "running")
            finish_branch_stage(current_stage, model_total, failures_before)
            model_by_member = {
                item.training_context.model_member_id: item for item in model_results
            }

            current_stage = "sample_decision_schedule"
            _check_cancelled(cancelled)
            schedule_key_set = {item.schedule_key for item in plan.branches}
            if any(item.defense_variant_key != "none" for item in plan.branches):
                schedule_key_set.add("weekly")
            schedule_keys = tuple(sorted(schedule_key_set))
            schedule_total = len(schedule_keys)
            _emit(callback, None, current_stage, 0, schedule_total, "running")
            failures_before = len(branch_failures)
            schedule_results: list[DecisionSchedule] = []
            for ordinal, key in enumerate(schedule_keys, start=1):
                _check_cancelled(cancelled)
                try:
                    schedule_results.append(self._schedules.build(bound_inputs, schedule_key=key))
                except Exception as error:
                    for branch in plan.branches:
                        depends_on_key = branch.schedule_key == key or (
                            key == "weekly" and branch.defense_variant_key != "none"
                        )
                        if depends_on_key:
                            fail_branch(branch, current_stage, error)
                _emit(callback, None, current_stage, ordinal, schedule_total, "running")
            finish_branch_stage(current_stage, schedule_total, failures_before)
            schedule_by_key = {item.schedule_key: item for item in schedule_results}

            current_stage = "build_strategy_targets"
            _check_cancelled(cancelled)
            branch_total = len(plan.branches)
            _emit(callback, None, current_stage, 0, branch_total, "running")
            failures_before = len(branch_failures)
            defense_result: RelativeStrengthDefenseResult | None = None
            if defense_variant_keys:
                try:
                    if len(defense_variant_keys) != 1:
                        raise ExperimentRuntimeError(
                            "experiment_runtime_supports_one_defense_policy_per_plan"
                        )
                    defense_variant_key = defense_variant_keys[0]
                    source_factor_definition_id = (
                        current_research_method_registry().defense_source_factor_definition_id(
                            defense_variant_key
                        )
                    )
                    defense_result = build_relative_strength_defense(
                        load_factor_dataset(factor_result, "factor_context_value_daily"),
                        schedule_by_key["weekly"],
                        defense_variant_key=defense_variant_key,
                        source_factor_definition_id=source_factor_definition_id,
                        source_factor_materialization_id=factor_result.materialization_id,
                    )
                except Exception as error:
                    for branch in plan.branches:
                        if branch.defense_variant_key != "none":
                            fail_branch(branch, "build_strategy_targets", error)

            strategy_results: dict[uuid.UUID, StrategyRuntimeResult] = {}
            cost_neutral_targets: dict[tuple[object, ...], StrategyRuntimeResult] = {}
            for ordinal, branch in enumerate(plan.branches, start=1):
                _check_cancelled(cancelled)
                if not active(branch):
                    _emit(callback, None, current_stage, ordinal, branch_total, "running")
                    continue
                target_key = (
                    branch.model_member_id,
                    branch.strategy_member_id,
                    branch.schedule_key,
                    branch.strategy_variant_key,
                    branch.strategy_preset_key,
                    branch.research_mode,
                    branch.defense_variant_key,
                )
                try:
                    cost_neutral = cost_neutral_targets.get(target_key)
                    if cost_neutral is None:
                        strategy = self._strategies.build_targets(
                            bound_inputs.context,
                            model_by_member[branch.model_member_id],
                            schedule_by_key[branch.schedule_key],
                            StrategyRunRequest(
                                cell_request_id=branch.cell_request_id,
                                strategy_member_id=branch.strategy_member_id,
                                model_member_id=branch.model_member_id,
                                variant_key=branch.strategy_variant_key,
                                preset_key=branch.strategy_preset_key,
                                research_mode=branch.research_mode,
                                defense_variant_key=branch.defense_variant_key,
                            ),
                        )
                        cost_neutral_targets[target_key] = strategy
                    else:
                        strategy = self._strategies.rebind_cell(
                            cost_neutral,
                            cell_request_id=branch.cell_request_id,
                        )
                    strategy_results[branch.cell_request_id] = strategy
                except Exception as error:
                    fail_branch(branch, current_stage, error)
                _emit(callback, None, current_stage, ordinal, branch_total, "running")

            resolved_branches: dict[uuid.UUID, ResolvedExperimentBranch] = {}
            timing_results: dict[uuid.UUID, MarketTimingOverlayResult] = {}
            for timing_binding in plan.timing_bindings:
                cell_id = timing_binding.cell_request_id
                if cell_id not in strategy_results:
                    continue
                branch = next(b for b in plan.branches if b.cell_request_id == cell_id)
                try:
                    timing_results[cell_id] = build_market_timing_overlay(
                        bound_inputs,
                        strategy_results[cell_id],
                        timing_binding.stream,
                        timing_binding.method,
                    )
                except Exception as error:
                    fail_branch(branch, current_stage, error)
            for branch in plan.branches:
                if not active(branch):
                    continue
                try:
                    resolved_branches[branch.cell_request_id] = _resolve_experiment_branch(
                        context=bound_inputs.context,
                        plan=plan,
                        branch=branch,
                        model=model_by_member[branch.model_member_id],
                        strategy=strategy_results[branch.cell_request_id],
                        defense=(defense_result if branch.defense_variant_key != "none" else None),
                        timing=timing_results.get(branch.cell_request_id),
                    )
                except Exception as error:
                    fail_branch(branch, current_stage, error)
            finish_branch_stage(current_stage, branch_total, failures_before)

            current_stage = "simulate_backtest"
            _check_cancelled(cancelled)
            _emit(callback, None, current_stage, 0, branch_total, "running")
            failures_before = len(branch_failures)
            backtest_results: dict[uuid.UUID, BacktestRuntimeResult] = {}
            for ordinal, branch in enumerate(plan.branches, start=1):
                _check_cancelled(cancelled)
                resolved = resolved_branches.get(branch.cell_request_id)
                if not active(branch) or resolved is None:
                    _emit(callback, None, current_stage, ordinal, branch_total, "running")
                    continue
                try:
                    backtest_results[branch.cell_request_id] = self._backtests.run(
                        bound_inputs,
                        strategy_results[branch.cell_request_id],
                        BacktestRunRequest(
                            resolved.experiment_run_id,
                            branch.cost_profile_key,
                        ),
                        (defense_result if branch.defense_variant_key != "none" else None),
                        **(
                            {"timing": timing_results[branch.cell_request_id]}
                            if branch.cell_request_id in timing_results
                            else {}
                        ),
                    )
                except Exception as error:
                    fail_branch(
                        branch,
                        current_stage,
                        error,
                        experiment_run_id=resolved.experiment_run_id,
                    )
                    _emit(
                        callback,
                        resolved.experiment_run_id,
                        current_stage,
                        0,
                        1,
                        "failed",
                    )
                else:
                    _emit(
                        callback,
                        resolved.experiment_run_id,
                        current_stage,
                        1,
                        1,
                        "completed",
                    )
                _emit(callback, None, current_stage, ordinal, branch_total, "running")
            finish_branch_stage(current_stage, branch_total, failures_before)

            current_stage = "evaluate_results"
            _check_cancelled(cancelled)
            _emit(callback, None, current_stage, 0, branch_total, "running")
            failures_before = len(branch_failures)
            cells: list[ExperimentCellResult] = []
            for ordinal, branch in enumerate(plan.branches, start=1):
                _check_cancelled(cancelled)
                resolved = resolved_branches.get(branch.cell_request_id)
                backtest = backtest_results.get(branch.cell_request_id)
                if not active(branch) or resolved is None or backtest is None:
                    _emit(callback, None, current_stage, ordinal, branch_total, "running")
                    continue
                try:
                    evaluation = self._evaluations.evaluate(bound_inputs, backtest)
                except Exception as error:
                    fail_branch(
                        branch,
                        current_stage,
                        error,
                        experiment_run_id=resolved.experiment_run_id,
                    )
                    _emit(
                        callback,
                        resolved.experiment_run_id,
                        current_stage,
                        0,
                        1,
                        "failed",
                    )
                else:
                    cells.append(
                        ExperimentCellResult(
                            experiment_run_id=resolved.experiment_run_id,
                            strategy=strategy_results[branch.cell_request_id],
                            backtest=backtest,
                            evaluation=evaluation,
                            timing=timing_results.get(branch.cell_request_id),
                        )
                    )
                    _emit(
                        callback,
                        resolved.experiment_run_id,
                        current_stage,
                        1,
                        1,
                        "completed",
                    )
                _emit(callback, None, current_stage, ordinal, branch_total, "running")
            finish_branch_stage(current_stage, branch_total, failures_before)
            return ExperimentPipelineResult(
                task_id=plan.task_id,
                plan_fingerprint=plan.fingerprint,
                context=bound_inputs.context,
                inputs=bound_inputs,
                input_load_diagnostic=input_load.diagnostic,
                factors=factor_result,
                signals=signal_result,
                models=tuple(model_results),
                schedules=tuple(schedule_results),
                cells=tuple(cells),
                branch_failures=tuple(
                    branch_failures[item.cell_request_id]
                    for item in plan.branches
                    if item.cell_request_id in branch_failures
                ),
            )
        except ExperimentCancelled:
            _emit(callback, None, current_stage, 0, 1, "cancelled")
            raise
        except Exception as error:
            _emit(callback, None, current_stage, 0, 1, "failed")
            raise ExperimentStageError(
                stage_key=current_stage,
                last_completed_stage=completed_stage,
                run_context_id=run_context_id,
                cause=error,
            ) from error


class TaskPlan(Protocol):
    @property
    def task_id(self) -> uuid.UUID: ...
    @property
    def fingerprint(self) -> str: ...


class TaskResult(Protocol):
    @property
    def branch_failures(self) -> tuple[object, ...]: ...
    @property
    def promotion_allowed(self) -> bool: ...
    @property
    def run_context_id(self) -> str: ...


PlanT = TypeVar("PlanT", bound=TaskPlan, default=ExperimentPlan)
ResultT = TypeVar("ResultT", bound=TaskResult, default=ExperimentPipelineResult)
RuntimePlanT = TypeVar("RuntimePlanT", bound=TaskPlan, contravariant=True)
RuntimeResultT = TypeVar("RuntimeResultT", bound=TaskResult, covariant=True)


class TaskRuntime(Protocol[RuntimePlanT, RuntimeResultT]):
    def run(
        self,
        plan: RuntimePlanT,
        *,
        on_progress: ProgressCallback | None = None,
        cancellation_requested: CancellationCheck | None = None,
    ) -> RuntimeResultT: ...
    def evict_inputs(self, run_context_id: str) -> bool: ...


@dataclass(frozen=True, slots=True)
class ExperimentTaskSnapshot(Generic[ResultT]):
    task_id: uuid.UUID
    plan_fingerprint: str
    status: TaskStatus
    submitted_at: datetime
    updated_at: datetime
    events: tuple[ExperimentProgressEvent, ...]
    result: ResultT | None = None
    error: str | None = None
    revision: int = 0
    attempt_count: int = 0
    maximum_attempts: int = 2
    cancellation_requested: bool = False
    failure: ExperimentTaskFailure | None = None
    attempts: tuple[ExperimentTaskAttempt, ...] = ()

    @property
    def retry_available(self) -> bool:
        if self.attempt_count >= self.maximum_attempts:
            return False
        if self.status == "cancelled":
            return True
        return self.status == "failed" and self.failure is not None and self.failure.retryable

    @property
    def promotion_allowed(self) -> bool:
        return (
            self.status == "completed" and self.result is not None and self.result.promotion_allowed
        )


class ExperimentTaskScheduler(Generic[PlanT, ResultT]):
    """Keep runs alive across page navigation without permanently storing research content."""

    def __init__(
        self,
        runtime: TaskRuntime[PlanT, ResultT],
        *,
        maximum_concurrent_tasks: int = 1,
        maximum_attempts: int = 2,
        execution_lane: ThreadPoolExecutor | None = None,
    ) -> None:
        if maximum_concurrent_tasks != 1:
            raise ValueError("v0.24 experiment scheduler requires one serial execution lane")
        if maximum_attempts < 1 or maximum_attempts > 3:
            raise ValueError("v0.24 experiment retry limit must be between one and three")
        self._runtime = runtime
        self._maximum_attempts = maximum_attempts
        self._owns_executor = execution_lane is None
        self._executor = execution_lane or ThreadPoolExecutor(
            max_workers=maximum_concurrent_tasks,
            thread_name_prefix="migratorybird-v024-experiment",
        )
        self._lock = threading.RLock()
        self._snapshots: dict[uuid.UUID, ExperimentTaskSnapshot[ResultT]] = {}
        self._cancel: dict[uuid.UUID, threading.Event] = {}
        self._futures: dict[uuid.UUID, Future[None]] = {}
        self._plans: dict[uuid.UUID, PlanT] = {}

    @property
    def execution_lane(self) -> ThreadPoolExecutor:
        """Shared serial lane for all session experiment structures."""
        return self._executor

    def submit(self, plan: PlanT) -> ExperimentTaskSnapshot[ResultT]:
        now = datetime.now(UTC)
        with self._lock:
            existing = self._snapshots.get(plan.task_id)
            if existing is not None:
                if existing.plan_fingerprint != plan.fingerprint:
                    raise ExperimentRuntimeError("experiment_task_id_was_reused_for_another_plan")
                return existing
            snapshot: ExperimentTaskSnapshot[ResultT] = ExperimentTaskSnapshot(
                task_id=plan.task_id,
                plan_fingerprint=plan.fingerprint,
                status="queued",
                submitted_at=now,
                updated_at=now,
                events=(),
                maximum_attempts=self._maximum_attempts,
            )
            self._snapshots[plan.task_id] = snapshot
            self._plans[plan.task_id] = plan
            cancellation = threading.Event()
            self._cancel[plan.task_id] = cancellation
            self._futures[plan.task_id] = submit_measured(
                self._executor,
                self._execute,
                plan,
                cancellation,
                check_guard=False,
            )
            return snapshot

    def get(self, task_id: uuid.UUID) -> ExperimentTaskSnapshot[ResultT]:
        with self._lock:
            try:
                return self._snapshots[task_id]
            except KeyError as error:
                raise LookupError(f"Experiment task not found: {task_id}") from error

    def cancel(self, task_id: uuid.UUID) -> ExperimentTaskSnapshot[ResultT]:
        with self._lock:
            snapshot = self.get(task_id)
            if snapshot.status in {"completed", "incomplete", "failed", "cancelled"}:
                return snapshot
            self._cancel[task_id].set()
            requested = replace(
                snapshot,
                cancellation_requested=True,
                updated_at=datetime.now(UTC),
                revision=snapshot.revision + 1,
            )
            self._snapshots[task_id] = requested
            if snapshot.status == "queued" and self._futures[task_id].cancel():
                self._set_status(task_id, "cancelled")
            return self._snapshots[task_id]

    def retry(self, task_id: uuid.UUID) -> ExperimentTaskSnapshot[ResultT]:
        """Retry the same immutable plan, never a client-modified replacement."""

        with self._lock:
            snapshot = self.get(task_id)
            if not snapshot.retry_available:
                raise ExperimentRuntimeError("experiment_task_retry_is_not_available")
            plan = self._plans[task_id]
            cancellation = threading.Event()
            now = datetime.now(UTC)
            self._cancel[task_id] = cancellation
            self._snapshots[task_id] = replace(
                snapshot,
                status="queued",
                updated_at=now,
                events=(),
                result=None,
                error=None,
                cancellation_requested=False,
                failure=None,
                revision=snapshot.revision + 1,
            )
            self._futures[task_id] = submit_measured(
                self._executor,
                self._execute,
                plan,
                cancellation,
                check_guard=False,
            )
            return self._snapshots[task_id]

    def wait(
        self,
        task_id: uuid.UUID,
        *,
        timeout: float | None = None,
    ) -> ExperimentTaskSnapshot[ResultT]:
        """Wait for a submitted task without consuming or releasing its session state."""

        with self._lock:
            self.get(task_id)
            future = self._futures[task_id]
        future.result(timeout=timeout)
        return self.get(task_id)

    def release(self, task_id: uuid.UUID) -> None:
        """Forget session-owned research state after the browser session releases it."""

        with self._lock:
            snapshot = self.get(task_id)
            if snapshot.status not in {"completed", "incomplete", "failed", "cancelled"}:
                raise ExperimentRuntimeError("running_experiment_task_cannot_be_released")
            self._snapshots.pop(task_id)
            self._cancel.pop(task_id, None)
            self._futures.pop(task_id, None)
            self._plans.pop(task_id, None)
            if snapshot.result is not None:
                self._runtime.evict_inputs(snapshot.result.run_context_id)
            elif snapshot.failure is not None and snapshot.failure.run_context_id is not None:
                self._runtime.evict_inputs(snapshot.failure.run_context_id)

    def close(self) -> None:
        if self._owns_executor:
            self._executor.shutdown(wait=True, cancel_futures=False)

    def _execute(self, plan: PlanT, cancellation: threading.Event) -> None:
        self._begin_attempt(plan.task_id)
        try:
            result = self._runtime.run(
                plan,
                on_progress=lambda event: self._record(plan.task_id, event),
                cancellation_requested=cancellation.is_set,
            )
        except ExperimentCancelled:
            self._set_status(plan.task_id, "cancelled")
        except Exception as error:
            LOGGER.exception("Experiment task %s failed", plan.task_id)
            failure = _classify_task_failure(error)
            self._set_status(
                plan.task_id,
                "failed",
                error=f"{type(error).__name__}: {error}",
                failure=failure,
            )
        else:
            status: TaskStatus = "incomplete" if result.branch_failures else "completed"
            self._set_status(plan.task_id, status, result=result)

    def _record(self, task_id: uuid.UUID, event: ExperimentProgressEvent) -> None:
        with self._lock:
            snapshot = self._snapshots[task_id]
            self._snapshots[task_id] = replace(
                snapshot,
                updated_at=event.updated_at,
                events=(*snapshot.events, event),
                revision=snapshot.revision + 1,
            )

    def _begin_attempt(self, task_id: uuid.UUID) -> None:
        with self._lock:
            snapshot = self._snapshots[task_id]
            now = datetime.now(UTC)
            attempt_number = snapshot.attempt_count + 1
            attempt = ExperimentTaskAttempt(
                attempt_number=attempt_number,
                status="running",
                started_at=now,
            )
            self._snapshots[task_id] = replace(
                snapshot,
                status="running",
                updated_at=now,
                attempt_count=attempt_number,
                attempts=(*snapshot.attempts, attempt),
                revision=snapshot.revision + 1,
            )

    def _set_status(
        self,
        task_id: uuid.UUID,
        status: TaskStatus,
        *,
        result: ResultT | None = None,
        error: str | None = None,
        failure: ExperimentTaskFailure | None = None,
    ) -> None:
        with self._lock:
            snapshot = self._snapshots[task_id]
            now = datetime.now(UTC)
            attempts = snapshot.attempts
            if attempts and status in {"completed", "incomplete", "failed", "cancelled"}:
                attempts = (
                    *attempts[:-1],
                    replace(
                        attempts[-1],
                        status=cast(AttemptStatus, status),
                        finished_at=now,
                        stages=_stage_diagnostics(snapshot.events, updated_at=now),
                        failure=failure,
                    ),
                )
            self._snapshots[task_id] = replace(
                snapshot,
                status=status,
                updated_at=now,
                result=result,
                error=error,
                failure=failure,
                attempts=attempts,
                revision=snapshot.revision + 1,
            )


def _check_cancelled(check: CancellationCheck) -> None:
    if check():
        raise ExperimentCancelled("experiment_cancelled_at_stage_boundary")


def _emit(
    callback: ProgressCallback,
    experiment_run_id: uuid.UUID | None,
    stage: StageKey,
    completed: int,
    total: int,
    status: ProgressStatus,
) -> None:
    callback(
        ExperimentProgressEvent(
            experiment_run_id=experiment_run_id,
            stage_key=stage,
            completed_units=completed,
            total_units=total,
            status=status,
            updated_at=datetime.now(UTC),
        )
    )


def _descendant_stages(stage: StageKey) -> tuple[StageKey, ...]:
    index = EXPERIMENT_STAGE_ORDER.index(stage)
    return EXPERIMENT_STAGE_ORDER[index + 1 :]


def _resolve_experiment_branch(
    *,
    context: ResolvedRunContext,
    plan: ExperimentPlan,
    branch: ExperimentBranchRequest,
    model: ModelRuntimeResult,
    strategy: StrategyRuntimeResult,
    defense: RelativeStrengthDefenseResult | None,
    timing: MarketTimingOverlayResult | None = None,
) -> ResolvedExperimentBranch:
    """Late-bind the final Run identity from every exact execution input."""

    methods = current_research_method_registry()
    policy = methods.backtest_policy
    environment = methods.market_environment(context.market_execution_environment_key)
    reserve_role = (
        None
        if branch.defense_variant_key == "none"
        else methods.defense_allocation(
            branch.defense_variant_key
        ).reserve_balance.accrual_policy.dataset_role
    )
    identity = {
        "contract_release_sha256": context.contract_release_sha256,
        "market_execution_environment_key": context.market_execution_environment_key,
        "asset_pool_revision_id": context.asset_pool_revision_id,
        "factor_dataset_ids": context.factor_dataset_ids,
        "signal_fingerprints": tuple(sorted(item.signal_fingerprint for item in plan.signal_views)),
        "training_context_id": model.training_context.training_context_id,
        "model_score_dataset_id": model.score_dataset_id,
        "model_definition_and_preset": model.request,
        "strategy_definition_and_preset": {
            "strategy_member_id": branch.strategy_member_id,
            "model_member_id": branch.model_member_id,
            "variant_key": branch.strategy_variant_key,
            "preset_key": branch.strategy_preset_key,
            "research_mode": branch.research_mode,
            "defense_variant_key": branch.defense_variant_key,
        },
        "strategy_target_id": strategy.target_dataset_id,
        "defense_definition_and_factor": (
            None
            if defense is None
            else (
                defense.defense_variant_key,
                defense.source_factor_definition_id,
                defense.source_factor_materialization_id,
                defense.result_fingerprint,
            )
        ),
        "decision_schedule_id": strategy.schedule.schedule_id,
        "resolved_window": context.window.identity_document(),
        "backtest_policy_key": policy.policy_key,
        "benchmark_data_binding_id": context.binding(
            environment.benchmark_dataset_role
        ).dataset_revision_id,
        "cost_profile_key": branch.cost_profile_key,
        "reserve_rate_data_binding_id": next(
            (
                item.dataset_revision_id
                for item in context.dataset_bindings
                if item.dataset_role == reserve_role
            ),
            None,
        ),
        "lifecycle_evidence_fingerprints": tuple(
            item.evidence_fingerprint for item in context.lifecycle_events
        ),
    }
    if set(identity) != set(policy.experiment_identity_fields):
        raise ExperimentRuntimeError("experiment_run_identity_fields_differ_from_contract")
    if timing is not None:
        configuration = identity["strategy_definition_and_preset"]
        assert isinstance(configuration, dict)
        configuration["market_timing_target_fingerprint"] = timing.fingerprint
    if context.unified_valuation:
        identity["strategy_definition_and_preset"]["unified_valuation_evidence"] = (
            context.valuation_evidence_fingerprint
        )
    fingerprint = sha256_hexdigest(identity)
    return ResolvedExperimentBranch(
        request=branch,
        experiment_run_id=uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"migratorybird:v0.24:experiment-run:{fingerprint}",
        ),
        experiment_run_fingerprint=fingerprint,
    )


def _stage_diagnostics(
    events: tuple[ExperimentProgressEvent, ...],
    *,
    updated_at: datetime,
) -> tuple[ExperimentStageDiagnostic, ...]:
    diagnostics: list[ExperimentStageDiagnostic] = []
    for stage in EXPERIMENT_STAGE_ORDER:
        selected = tuple(item for item in events if item.stage_key == stage)
        if not selected:
            continue
        statuses = {item.status for item in selected}
        if "failed" in statuses:
            status: ProgressStatus = "failed"
        elif "cancelled" in statuses:
            status = "cancelled"
        elif "completed" in statuses:
            status = "completed"
        else:
            status = "running"
        started_at = min(item.updated_at for item in selected)
        last_event_at = max(item.updated_at for item in selected)
        effective_updated_at = updated_at if status == "running" else last_event_at
        diagnostics.append(
            ExperimentStageDiagnostic(
                stage_key=stage,
                status=status,
                completed_units=max(item.completed_units for item in selected),
                total_units=max(item.total_units for item in selected),
                started_at=started_at,
                updated_at=effective_updated_at,
                elapsed_seconds=max(
                    0.0,
                    (effective_updated_at - started_at).total_seconds(),
                ),
            )
        )
    return tuple(diagnostics)


def task_stage_diagnostics(
    snapshot: ExperimentTaskSnapshot[ResultT],
) -> tuple[ExperimentStageDiagnostic, ...]:
    """Expose the latest attempt without leaking runtime objects to the API."""

    return _stage_diagnostics(snapshot.events, updated_at=snapshot.updated_at)


def _classify_task_failure(error: Exception) -> ExperimentTaskFailure:
    stage_error = error if isinstance(error, ExperimentStageError) else None
    source = stage_error.cause if stage_error is not None else error
    source_module = type(source).__module__
    if isinstance(source, (TimeoutError, ConnectionError, OSError)) or source_module.startswith(
        ("sqlalchemy", "psycopg")
    ):
        kind: FailureKind = "infrastructure"
        retryable = True
    elif isinstance(source, (ValueError, LookupError, KeyError)):
        kind = "contract_validation"
        retryable = False
    elif isinstance(source, RuntimeError):
        kind = "runtime"
        retryable = False
    else:
        kind = "internal"
        retryable = False
    return ExperimentTaskFailure(
        kind=kind,
        retryable=retryable,
        stage_key=stage_error.stage_key if stage_error is not None else None,
        last_completed_stage=(
            stage_error.last_completed_stage if stage_error is not None else None
        ),
        run_context_id=stage_error.run_context_id if stage_error is not None else None,
        error_type=type(source).__name__,
        summary=f"{type(source).__name__}: {source}"[:1000],
        occurred_at=datetime.now(UTC),
    )


__all__ = [
    "ExperimentBranchFailure",
    "ExperimentBranchRequest",
    "ExperimentCancelled",
    "ExperimentCellResult",
    "ExperimentPipelineResult",
    "ExperimentPlan",
    "ExperimentProgressEvent",
    "ExperimentRuntime",
    "ExperimentRuntimeError",
    "ExperimentStageDiagnostic",
    "ExperimentStageError",
    "ExperimentTaskAttempt",
    "ExperimentTaskFailure",
    "EXPERIMENT_STAGE_ORDER",
    "ExperimentTaskScheduler",
    "ExperimentTaskSnapshot",
    "ProgressStatus",
    "ResolvedExperimentBranch",
    "StageKey",
    "TaskStatus",
    "task_stage_diagnostics",
]
