"""One ephemeral v0.24 experiment pipeline and process-local task scheduler."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal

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
from style_rotation.signal.materialization import (
    SignalMaterializationResult,
    SignalMaterializationService,
)
from style_rotation.signal.views import CompiledSignalView
from style_rotation.strategy.defense import (
    DEFENSE_VARIANT_KEY,
    SOURCE_FACTOR_DEFINITION_ID,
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
TaskStatus = Literal["queued", "running", "completed", "failed", "cancelled"]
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


@dataclass(frozen=True, slots=True)
class ExperimentBranchRequest:
    experiment_run_id: uuid.UUID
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
class ExperimentPlan:
    task_id: uuid.UUID
    run_context_request: RunContextRequest
    factor_request: FactorMaterializationRequest
    signal_views: tuple[CompiledSignalView, ...]
    model_requests: tuple[ModelRunRequest, ...]
    branches: tuple[ExperimentBranchRequest, ...]

    def __post_init__(self) -> None:
        model_ids = tuple(item.model_member_id for item in self.model_requests)
        run_ids = tuple(item.experiment_run_id for item in self.branches)
        if not self.signal_views or not self.model_requests or not self.branches:
            raise ExperimentRuntimeError("experiment_plan_has_an_empty_stage")
        if len(model_ids) != len(set(model_ids)):
            raise ExperimentRuntimeError("experiment_plan_model_members_are_duplicated")
        if len(run_ids) != len(set(run_ids)):
            raise ExperimentRuntimeError("experiment_plan_run_ids_are_duplicated")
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
            )
            costs_by_cell.setdefault(cell, set()).add(branch.cost_profile_key)
        if any(not required_costs.issubset(costs) for costs in costs_by_cell.values()):
            raise ExperimentRuntimeError("experiment_cell_lacks_required_cost_sensitivity")

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(
            {
                "schema": "migratory_bird.experiment_plan.v0.24",
                "run_context_request": self.run_context_request,
                "factor_request": self.factor_request,
                "signal_view_fingerprints": tuple(
                    item.signal_fingerprint for item in self.signal_views
                ),
                "model_requests": self.model_requests,
                "branches": self.branches,
            }
        )


@dataclass(frozen=True, slots=True)
class ExperimentProgressEvent:
    experiment_run_id: uuid.UUID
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


@dataclass(frozen=True, slots=True)
class ExperimentPipelineResult:
    task_id: uuid.UUID
    plan_fingerprint: str
    context: ResolvedRunContext
    inputs: ResolvedRunInputs
    factors: FactorMaterializationResult
    signals: SignalMaterializationResult
    models: tuple[ModelRuntimeResult, ...]
    schedules: tuple[DecisionSchedule, ...]
    cells: tuple[ExperimentCellResult, ...]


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

    def run(
        self,
        plan: ExperimentPlan,
        *,
        on_progress: ProgressCallback | None = None,
        cancellation_requested: CancellationCheck | None = None,
    ) -> ExperimentPipelineResult:
        callback = on_progress or (lambda _: None)
        cancelled = cancellation_requested or (lambda: False)
        branch_ids = tuple(item.experiment_run_id for item in plan.branches)
        current_stage: StageKey = "resolve_inputs"
        completed_stage: StageKey | None = None
        try:
            _check_cancelled(cancelled)
            _emit_all(callback, branch_ids, current_stage, 0, 1, "running")
            context = self._run_contexts.resolve(plan.run_context_request)
            inputs = self._run_contexts.load_required_inputs(context)
            _emit_all(callback, branch_ids, current_stage, 1, 1, "completed")
            completed_stage = current_stage

            current_stage = "resolve_window"
            _check_cancelled(cancelled)
            _emit_all(callback, branch_ids, current_stage, 0, 1, "running")
            if context.window != plan.run_context_request.window:
                raise ExperimentRuntimeError("experiment_resolved_window_differs_from_request")
            _emit_all(callback, branch_ids, current_stage, 1, 1, "completed")
            completed_stage = current_stage

            current_stage = "resolve_or_materialize_factors"
            _check_cancelled(cancelled)
            _emit_all(callback, branch_ids, current_stage, 0, 1, "running")
            required_factor_ids = set(plan.factor_request.definition_ids)
            if any(item.defense_variant_key == DEFENSE_VARIANT_KEY for item in plan.branches):
                required_factor_ids.add(SOURCE_FACTOR_DEFINITION_ID)
            factor_request = replace(
                plan.factor_request,
                definition_ids=tuple(sorted(required_factor_ids)),
            )
            factor_result = self._factors.materialize(inputs, factor_request)
            bound_inputs = inputs.bind_factor_context(factor_result.context)
            _emit_all(callback, branch_ids, current_stage, 1, 1, "completed")
            completed_stage = current_stage

            current_stage = "materialize_signals"
            _check_cancelled(cancelled)
            _emit_all(callback, branch_ids, current_stage, 0, 1, "running")
            signal_result = self._signals.materialize(
                factor_result,
                signal_views=plan.signal_views,
            )
            _emit_all(callback, branch_ids, current_stage, 1, 1, "completed")
            completed_stage = current_stage

            current_stage = "assemble_training_context"
            _check_cancelled(cancelled)
            model_total = len(plan.model_requests)
            _emit_all(callback, branch_ids, current_stage, 0, model_total, "running")
            prepared_models: list[PreparedModelRun] = []
            for ordinal, request in enumerate(plan.model_requests, start=1):
                _check_cancelled(cancelled)
                prepared_models.append(self._models.prepare(bound_inputs, signal_result, request))
                _emit_all(callback, branch_ids, current_stage, ordinal, model_total, "running")
            _emit_all(callback, branch_ids, current_stage, model_total, model_total, "completed")
            completed_stage = current_stage

            current_stage = "train_and_score_daily_model"
            _check_cancelled(cancelled)
            _emit_all(callback, branch_ids, current_stage, 0, model_total, "running")
            model_results: list[ModelRuntimeResult] = []
            for ordinal, prepared in enumerate(prepared_models, start=1):
                _check_cancelled(cancelled)
                model_results.append(self._models.run_prepared(signal_result, prepared))
                _emit_all(callback, branch_ids, current_stage, ordinal, model_total, "running")
            _emit_all(callback, branch_ids, current_stage, model_total, model_total, "completed")
            completed_stage = current_stage
            model_by_member = {
                item.training_context.model_member_id: item for item in model_results
            }

            current_stage = "sample_decision_schedule"
            _check_cancelled(cancelled)
            schedule_key_set = {item.schedule_key for item in plan.branches}
            if any(item.defense_variant_key != "none" for item in plan.branches):
                schedule_key_set.add("weekly")
            schedule_keys = tuple(sorted(schedule_key_set))
            _emit_all(callback, branch_ids, current_stage, 0, len(schedule_keys), "running")
            schedule_results: list[DecisionSchedule] = []
            for ordinal, key in enumerate(schedule_keys, start=1):
                _check_cancelled(cancelled)
                schedule_results.append(self._schedules.build(bound_inputs, schedule_key=key))
                _emit_all(
                    callback,
                    branch_ids,
                    current_stage,
                    ordinal,
                    len(schedule_keys),
                    "running",
                )
            _emit_all(
                callback,
                branch_ids,
                current_stage,
                len(schedule_keys),
                len(schedule_keys),
                "completed",
            )
            completed_stage = current_stage
            schedule_by_key = {item.schedule_key: item for item in schedule_results}

            defense_result: RelativeStrengthDefenseResult | None = None
            if any(item.defense_variant_key == DEFENSE_VARIANT_KEY for item in plan.branches):
                defense_result = build_relative_strength_defense(
                    load_factor_dataset(factor_result, "factor_context_value_daily"),
                    schedule_by_key["weekly"],
                    source_factor_materialization_id=factor_result.materialization_id,
                )

            strategy_results: dict[uuid.UUID, StrategyRuntimeResult] = {}
            cost_neutral_targets: dict[tuple[object, ...], StrategyRuntimeResult] = {}
            current_stage = "build_strategy_targets"
            _check_cancelled(cancelled)
            branch_total = len(plan.branches)
            _emit_all(callback, branch_ids, current_stage, 0, branch_total, "running")
            for ordinal, branch in enumerate(plan.branches, start=1):
                _check_cancelled(cancelled)
                target_key = (
                    branch.model_member_id,
                    branch.strategy_member_id,
                    branch.schedule_key,
                    branch.strategy_variant_key,
                    branch.strategy_preset_key,
                    branch.research_mode,
                    branch.defense_variant_key,
                )
                cost_neutral = cost_neutral_targets.get(target_key)
                if cost_neutral is None:
                    strategy = self._strategies.build_targets(
                        bound_inputs.context,
                        model_by_member[branch.model_member_id],
                        schedule_by_key[branch.schedule_key],
                        StrategyRunRequest(
                            experiment_run_id=branch.experiment_run_id,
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
                    strategy = self._strategies.rebind_experiment(
                        cost_neutral,
                        experiment_run_id=branch.experiment_run_id,
                    )
                strategy_results[branch.experiment_run_id] = strategy
                _emit_all(callback, branch_ids, current_stage, ordinal, branch_total, "running")
            _emit_all(callback, branch_ids, current_stage, branch_total, branch_total, "completed")
            completed_stage = current_stage

            current_stage = "simulate_backtest"
            _check_cancelled(cancelled)
            _emit_all(callback, branch_ids, current_stage, 0, branch_total, "running")
            backtest_results: dict[uuid.UUID, BacktestRuntimeResult] = {}
            for ordinal, branch in enumerate(plan.branches, start=1):
                _check_cancelled(cancelled)
                backtest_results[branch.experiment_run_id] = self._backtests.run(
                    bound_inputs,
                    strategy_results[branch.experiment_run_id],
                    BacktestRunRequest(branch.experiment_run_id, branch.cost_profile_key),
                    (
                        defense_result
                        if branch.defense_variant_key == DEFENSE_VARIANT_KEY
                        else None
                    ),
                )
                _emit_all(callback, branch_ids, current_stage, ordinal, branch_total, "running")
            _emit_all(callback, branch_ids, current_stage, branch_total, branch_total, "completed")
            completed_stage = current_stage

            current_stage = "evaluate_results"
            _check_cancelled(cancelled)
            _emit_all(callback, branch_ids, current_stage, 0, branch_total, "running")
            cells: list[ExperimentCellResult] = []
            for ordinal, branch in enumerate(plan.branches, start=1):
                _check_cancelled(cancelled)
                backtest = backtest_results[branch.experiment_run_id]
                cells.append(
                    ExperimentCellResult(
                        experiment_run_id=branch.experiment_run_id,
                        strategy=strategy_results[branch.experiment_run_id],
                        backtest=backtest,
                        evaluation=self._evaluations.evaluate(bound_inputs, backtest),
                    )
                )
                _emit_all(callback, branch_ids, current_stage, ordinal, branch_total, "running")
            _emit_all(callback, branch_ids, current_stage, branch_total, branch_total, "completed")
            return ExperimentPipelineResult(
                task_id=plan.task_id,
                plan_fingerprint=plan.fingerprint,
                context=bound_inputs.context,
                inputs=bound_inputs,
                factors=factor_result,
                signals=signal_result,
                models=tuple(model_results),
                schedules=tuple(schedule_results),
                cells=tuple(cells),
            )
        except ExperimentCancelled:
            _emit_all(callback, branch_ids, current_stage, 0, 1, "cancelled")
            raise
        except Exception as error:
            detail = f"{type(error).__name__}: {error}; last_completed={completed_stage}"
            _emit_all(callback, branch_ids, current_stage, 0, 1, "failed")
            raise ExperimentRuntimeError(detail) from error


@dataclass(frozen=True, slots=True)
class ExperimentTaskSnapshot:
    task_id: uuid.UUID
    plan_fingerprint: str
    status: TaskStatus
    submitted_at: datetime
    updated_at: datetime
    events: tuple[ExperimentProgressEvent, ...]
    result: ExperimentPipelineResult | None = None
    error: str | None = None
    revision: int = 0


class ExperimentTaskScheduler:
    """Keep runs alive across page navigation without permanently storing research content."""

    def __init__(self, runtime: ExperimentRuntime, *, maximum_concurrent_tasks: int = 1) -> None:
        if maximum_concurrent_tasks != 1:
            raise ValueError("v0.24 experiment scheduler requires one serial execution lane")
        self._runtime = runtime
        self._executor = ThreadPoolExecutor(
            max_workers=maximum_concurrent_tasks,
            thread_name_prefix="migratorybird-v024-experiment",
        )
        self._lock = threading.RLock()
        self._snapshots: dict[uuid.UUID, ExperimentTaskSnapshot] = {}
        self._cancel: dict[uuid.UUID, threading.Event] = {}
        self._futures: dict[uuid.UUID, Future[None]] = {}

    def submit(self, plan: ExperimentPlan) -> ExperimentTaskSnapshot:
        now = datetime.now(UTC)
        with self._lock:
            existing = self._snapshots.get(plan.task_id)
            if existing is not None:
                if existing.plan_fingerprint != plan.fingerprint:
                    raise ExperimentRuntimeError("experiment_task_id_was_reused_for_another_plan")
                return existing
            snapshot = ExperimentTaskSnapshot(
                task_id=plan.task_id,
                plan_fingerprint=plan.fingerprint,
                status="queued",
                submitted_at=now,
                updated_at=now,
                events=(),
            )
            self._snapshots[plan.task_id] = snapshot
            cancellation = threading.Event()
            self._cancel[plan.task_id] = cancellation
            self._futures[plan.task_id] = self._executor.submit(
                self._execute,
                plan,
                cancellation,
            )
            return snapshot

    def get(self, task_id: uuid.UUID) -> ExperimentTaskSnapshot:
        with self._lock:
            try:
                return self._snapshots[task_id]
            except KeyError as error:
                raise LookupError(f"Experiment task not found: {task_id}") from error

    def cancel(self, task_id: uuid.UUID) -> ExperimentTaskSnapshot:
        with self._lock:
            snapshot = self.get(task_id)
            if snapshot.status in {"completed", "failed", "cancelled"}:
                return snapshot
            self._cancel[task_id].set()
            return snapshot

    def wait(self, task_id: uuid.UUID, *, timeout: float | None = None) -> ExperimentTaskSnapshot:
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
            if snapshot.status not in {"completed", "failed", "cancelled"}:
                raise ExperimentRuntimeError("running_experiment_task_cannot_be_released")
            self._snapshots.pop(task_id)
            self._cancel.pop(task_id, None)
            self._futures.pop(task_id, None)

    def close(self) -> None:
        self._executor.shutdown(wait=True, cancel_futures=False)

    def _execute(self, plan: ExperimentPlan, cancellation: threading.Event) -> None:
        self._set_status(plan.task_id, "running")
        try:
            result = self._runtime.run(
                plan,
                on_progress=lambda event: self._record(plan.task_id, event),
                cancellation_requested=cancellation.is_set,
            )
        except ExperimentCancelled:
            self._set_status(plan.task_id, "cancelled")
        except Exception as error:
            self._set_status(
                plan.task_id,
                "failed",
                error=f"{type(error).__name__}: {error}",
            )
        else:
            self._set_status(plan.task_id, "completed", result=result)

    def _record(self, task_id: uuid.UUID, event: ExperimentProgressEvent) -> None:
        with self._lock:
            snapshot = self._snapshots[task_id]
            self._snapshots[task_id] = replace(
                snapshot,
                updated_at=event.updated_at,
                events=(*snapshot.events, event),
                revision=snapshot.revision + 1,
            )

    def _set_status(
        self,
        task_id: uuid.UUID,
        status: TaskStatus,
        *,
        result: ExperimentPipelineResult | None = None,
        error: str | None = None,
    ) -> None:
        with self._lock:
            snapshot = self._snapshots[task_id]
            self._snapshots[task_id] = replace(
                snapshot,
                status=status,
                updated_at=datetime.now(UTC),
                result=result,
                error=error,
                revision=snapshot.revision + 1,
            )


def _check_cancelled(check: CancellationCheck) -> None:
    if check():
        raise ExperimentCancelled("experiment_cancelled_at_stage_boundary")


def _emit_all(
    callback: ProgressCallback,
    run_ids: tuple[uuid.UUID, ...],
    stage: StageKey,
    completed: int,
    total: int,
    status: ProgressStatus,
) -> None:
    now = datetime.now(UTC)
    for run_id in run_ids:
        callback(
            ExperimentProgressEvent(
                experiment_run_id=run_id,
                stage_key=stage,
                completed_units=completed,
                total_units=total,
                status=status,
                updated_at=now,
            )
        )


__all__ = [
    "ExperimentBranchRequest",
    "ExperimentCancelled",
    "ExperimentCellResult",
    "ExperimentPipelineResult",
    "ExperimentPlan",
    "ExperimentProgressEvent",
    "ExperimentRuntime",
    "ExperimentRuntimeError",
    "EXPERIMENT_STAGE_ORDER",
    "ExperimentTaskScheduler",
    "ExperimentTaskSnapshot",
    "ProgressStatus",
    "StageKey",
    "TaskStatus",
]
