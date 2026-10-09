"""Session-owned framework plans; shared experiment lane and WP3 execution."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal, cast
from uuid import UUID, uuid4

import pandas as pd
from pydantic import Field, model_validator

from style_rotation.api.errors import public_diagnostic_summary
from style_rotation.api.experiment_tasks import (
    _attempt_response,
    _failure_response,
    _stage_response,
)
from style_rotation.api.schemas import (
    CurrentExperimentExecutionStats,
    CurrentExperimentPerformance,
    CurrentExperimentProgressEvent,
    CurrentExperimentStageDiagnostic,
    CurrentExperimentTaskAttempt,
    CurrentExperimentTaskFailure,
)
from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.catalog.strategy_framework import (
    FrameworkExperimentSelection,
    Frequency,
    SubjectSelection,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.core.contract_types import StrictModel
from style_rotation.data.asset_pool import AssetPoolProfile, AssetPoolService, ResolvedAssetPool
from style_rotation.data.manual_selection import DURABLE_TERMINAL_DATE
from style_rotation.experiment.asset_eligibility import (
    build_dynamic_pool_eligibility,
    build_strict_subset_eligibility,
)
from style_rotation.experiment.backtest_runtime import InvestmentBacktestResult
from style_rotation.experiment.compilation import _model_readiness_sessions, _pool_sessions
from style_rotation.experiment.evaluation_runtime import EvaluationRuntimeResult
from style_rotation.experiment.framework_inputs import (
    FrameworkInputResolver,
    FrameworkInputSnapshot,
    ResolvedFrameworkInputs,
)
from style_rotation.experiment.framework_runtime import (
    FrameworkExperimentResult,
    PreparedFrameworkExecution,
    prepare_framework_execution,
    run_framework_experiment,
)
from style_rotation.experiment.market_environment import resolve_market_execution_environment
from style_rotation.experiment.run_context import (
    ResolvedRunContext,
    ResolvedRunWindow,
    RunContextService,
)
from style_rotation.experiment.runtime import (
    CancellationCheck,
    ExperimentCancelled,
    ExperimentProgressEvent,
    ExperimentRuntimeError,
    ExperimentStageError,
    ExperimentTaskScheduler,
    ProgressCallback,
    StageKey,
    task_stage_diagnostics,
)
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.materialization import FactorMaterializationService
from style_rotation.model.runtime import ModelRunRequest
from style_rotation.runtime.task_policy import submit_measured
from style_rotation.signal.materialization import SignalMaterializationService
from style_rotation.strategy.framework_runtime import (
    FrameworkTargetResult,
    cross_sectional_coverage_gaps,
)
from style_rotation.strategy.market_timing import TimingTargetDecision


class FrameworkDraft(StrictModel):
    selection: FrameworkExperimentSelection | FactorExperimentSelection
    start: date | None = None
    end: date | None = None
    maximum_signal_age_days: int = Field(default=10, ge=1, le=60)

    @model_validator(mode="after")
    def dates(self) -> FrameworkDraft:
        if self.start and self.end and self.start >= self.end:
            raise ValueError("framework_window_reversed")
        return self


class FrameworkWindow(StrictModel):
    start: date
    end: date
    history_start: date


class FrameworkCompiled(StrictModel):
    compiled_id: UUID
    fingerprint: str
    start: date
    end: date
    history_start: date
    branch_count: int
    selection: FrameworkExperimentSelection | FactorExperimentSelection
    window_notes: list[str] = Field(default_factory=list)


class FrameworkSubmit(StrictModel):
    compiled_id: UUID
    submission_key: UUID


class FrameworkTask(StrictModel):
    task_id: UUID
    compiled_id: UUID
    status: Literal["queued", "running", "completed", "incomplete", "failed", "cancelled"]
    stage: str
    completed_units: int
    total_units: int
    updated_at: datetime
    error: str | None = None
    cancellation_requested: bool = False
    revision: int
    submitted_at: datetime
    attempt_count: int
    maximum_attempts: int
    retry_available: bool
    result_available: bool
    successful_branch_count: int
    failed_branch_count: int
    product_promotion_allowed: bool
    failure: CurrentExperimentTaskFailure | None


class FrameworkTaskDetail(StrictModel):
    task: FrameworkTask
    configuration: FrameworkDraft
    compiled: FrameworkCompiled
    stages: list[CurrentExperimentStageDiagnostic]
    attempts: list[CurrentExperimentTaskAttempt]
    branch_failures: list[dict[str, object]]
    events: list[CurrentExperimentProgressEvent]
    prepared_inputs_reused: bool


class FrameworkPathSummary(StrictModel):
    result_id: UUID
    cross_frequency: Frequency | None
    timing_frequency: Frequency | None
    cost_profile: str
    total_return: float
    cagr: float | None
    sharpe_ratio: float | None
    metric_reasons: dict[str, str]
    maximum_drawdown: float | None
    sessions: int
    target_fingerprint: str


class FrameworkResultSummary(StrictModel):
    task_id: UUID
    input_fingerprint: str
    paths: list[FrameworkPathSummary]


class FrameworkPathDetail(StrictModel):
    task_id: UUID
    result_id: UUID
    evaluation_id: UUID
    evaluation_fingerprint: str
    methodology_key: str
    performance: CurrentExperimentPerformance
    configuration: FrameworkDraft
    provenance: dict[str, object]
    execution_summary: dict[str, float | int]
    targets: list[dict[str, object]]
    timing_trace: list[dict[str, object]]
    recent_trades: list[dict[str, object]]
    total_targets: int
    total_timing_rows: int


class FrameworkEvidence(StrictModel):
    task_id: UUID
    result_id: UUID
    evaluation_id: UUID
    evaluation_fingerprint: str
    methodology_key: str
    configuration: FrameworkDraft
    provenance: dict[str, object]
    windows: list[dict[str, object]]
    metrics: list[dict[str, object]]
    trades: list[dict[str, object]]
    holdings: list[dict[str, object]]
    # Full evidence is downloaded explicitly, never loaded for chart display.
    daily_path: list[dict[str, object]]
    targets: list[dict[str, object]]
    timing_trace: list[dict[str, object]]


@dataclass
class _Plan:
    owner: str
    draft: FrameworkDraft
    compiled: FrameworkCompiled
    window: ResolvedRunWindow
    resolved: ResolvedFrameworkInputs
    request_fingerprint: str
    prepared: PreparedFrameworkExecution | None = None
    owned_contexts: tuple[ResolvedRunContext, ...] = ()
    maintenance_stop_before: date | None = None
    owned_admission_key: str | None = None


@dataclass(frozen=True)
class _ExecutionPlan:
    task_id: UUID
    source: _Plan

    @property
    def fingerprint(self) -> str:
        return self.source.compiled.fingerprint


class _FrameworkExecution:
    def __init__(self, service: FrameworkSessionService) -> None:
        self.service = service

    def evict_inputs(self, run_context_id: str) -> bool:
        # Plan references are released by the owner after the scheduler has stopped.
        return False

    def run(
        self,
        plan: _ExecutionPlan,
        *,
        on_progress: ProgressCallback | None = None,
        cancellation_requested: CancellationCheck | None = None,
    ) -> FrameworkExperimentResult:
        source, svc = plan.source, self.service
        callback = on_progress or (lambda _: None)
        cancelled = cancellation_requested or (lambda: False)
        stage: StageKey = "resolve_inputs"
        last_completed: StageKey | None = None
        previous: tuple[StageKey, int, int] | None = None

        def check() -> None:
            if cancelled():
                raise ExperimentCancelled("framework_cancelled_at_safe_boundary")

        def progress(name: str, done: int, total: int) -> None:
            nonlocal stage, last_completed, previous
            check()
            mapped = cast(StageKey, {"model_scores": "train_and_score_daily_model"}.get(name, name))
            if previous is not None and previous[0] != mapped:
                callback(
                    ExperimentProgressEvent(
                        None, previous[0], previous[2], previous[2], "completed", datetime.now(UTC)
                    )
                )
                last_completed = previous[0]
            stage = mapped
            callback(
                ExperimentProgressEvent(None, stage, done, total, "running", datetime.now(UTC))
            )
            previous = (stage, done, total)

        try:
            check()
            result = run_framework_experiment(
                source.draft.selection,
                window=source.window,
                resolver=svc.resolver,
                contexts=svc.contexts,
                factors=svc.factors,
                signals=svc.signals,
                maximum_signal_age=timedelta(days=source.draft.maximum_signal_age_days),
                resolved_inputs=source.resolved,
                on_progress=progress,
                check_cancelled=check,
                prepared_execution=source.prepared,
                maintenance_stop_before=source.maintenance_stop_before,
            )
            check()
            if previous:
                callback(
                    ExperimentProgressEvent(
                        None, previous[0], previous[2], previous[2], "completed", datetime.now(UTC)
                    )
                )
            for failure in result.branch_failures:
                callback(
                    ExperimentProgressEvent(
                        None,
                        failure.stage,
                        0,
                        source.compiled.branch_count,
                        "failed",
                        datetime.now(UTC),
                    )
                )
            return result
        except ExperimentCancelled:
            callback(
                ExperimentProgressEvent(
                    None,
                    stage,
                    previous[1] if previous else 0,
                    previous[2] if previous else 1,
                    "cancelled",
                    datetime.now(UTC),
                )
            )
            raise
        except Exception as error:
            callback(
                ExperimentProgressEvent(
                    None,
                    stage,
                    previous[1] if previous else 0,
                    previous[2] if previous else 1,
                    "failed",
                    datetime.now(UTC),
                )
            )
            raise ExperimentStageError(
                stage_key=stage,
                last_completed_stage=last_completed,
                run_context_id=source.resolved.investment.run_context_id,
                cause=error,
            ) from error


class FrameworkSessionService:
    def __init__(
        self,
        pools: AssetPoolService,
        contexts: RunContextService,
        factors: FactorMaterializationService,
        signals: SignalMaterializationService,
        *,
        data_root: Path,
        execution_lane: ThreadPoolExecutor,
        maximum_attempts: int = 2,
        unified_inputs: bool = False,
    ) -> None:
        self.pools, self.contexts, self.factors, self.signals = pools, contexts, factors, signals
        self.data_root, self.lane = data_root, execution_lane
        if unified_inputs:
            if contexts._unified_assets is None:
                raise ValueError("unified_asset_reader_not_configured")
            contexts._unified_assets._candidate()
        self.unified_inputs = unified_inputs
        self.resolver = FrameworkInputResolver(pools, contexts)
        self.lock = threading.RLock()
        self.plans: dict[UUID, _Plan] = {}
        self.scheduler = ExperimentTaskScheduler[_ExecutionPlan, FrameworkExperimentResult](
            _FrameworkExecution(self),
            execution_lane=execution_lane,
            maximum_attempts=maximum_attempts,
        )
        self.task_plans: dict[UUID, UUID] = {}
        self.submissions: dict[tuple[str, UUID], UUID] = {}

    def _resolve_window(
        self,
        draft: FrameworkDraft,
        *,
        profile: AssetPoolProfile = "research_backtest",
        dependency_bounds: tuple[date, date] | None = None,
        input_snapshot: FrameworkInputSnapshot | None = None,
    ) -> tuple[ResolvedRunWindow, dict[str, ResolvedAssetPool], tuple[date, ...]]:
        selection = draft.selection
        if self.unified_inputs and input_snapshot is None:
            from style_rotation.experiment.factor_session import window_projection
            from style_rotation.experiment.framework_snapshot import (
                build_framework_snapshot,
            )

            projected = (
                draft.model_copy(
                    update={"selection": window_projection(self, selection, profile=profile)}
                )
                if isinstance(selection, FactorExperimentSelection)
                else draft
            )
            _, resolved_window = build_framework_snapshot(
                self, projected, profile=profile, with_window=True
            )
            return resolved_window
        if input_snapshot is not None and isinstance(selection, FactorExperimentSelection):
            raise ValueError("factor_owned_snapshot_requires_dependency_adapter")
        if input_snapshot is not None and input_snapshot.unified_inputs:
            from style_rotation.experiment.framework_snapshot import resolve_snapshot_window

            return resolve_snapshot_window(self, draft, input_snapshot, profile=profile)
        if isinstance(selection, FactorExperimentSelection):
            from style_rotation.experiment.factor_session import (
                dependency_coverage,
                window_projection,
            )

            projection = window_projection(self, selection, profile=profile)
            channels = {
                projection.investment.activation_channel,
                *(s.activation_channel for b in projection.branches for s in b.signals.sources),
            }
            snapshot = FrameworkInputSnapshot(
                tuple(
                    self.pools.resolve(profile=profile, activation_channel=c)
                    for c in sorted(channels)
                )
            )
            return self._resolve_window(
                draft.model_copy(update={"selection": projection}),
                profile=profile,
                dependency_bounds=dependency_coverage(
                    self, projection, profile=profile, snapshot=snapshot
                ),
                input_snapshot=snapshot,
            )
        channels = {
            selection.investment.activation_channel,
            *(s.activation_channel for b in selection.branches for s in b.signals.sources),
        }
        pools = {
            key: (
                input_snapshot.pool(key, profile)
                if input_snapshot is not None
                else self.pools.resolve(profile=profile, activation_channel=key)
            )
            for key in sorted(channels)
        }
        investment = pools[selection.investment.activation_channel]
        start = max(p.coverage_start for p in pools.values())
        end = min(p.coverage_end for p in pools.values())
        if dependency_bounds is not None:
            start, end = max(start, dependency_bounds[0]), min(end, dependency_bounds[1])
        for branch in selection.branches:
            for source in branch.signals.sources:
                pool = pools[source.activation_channel]
                members = [
                    state
                    for state in pool.asset_states
                    if state.population_available
                    and (
                        source.selection.mode == "all_pool"
                        or state.security_key in source.selection.subject_keys
                    )
                ]
                if not members:
                    raise ValueError("framework_source_has_no_available_subjects")
                start = max(
                    start, min(state.effective_from or pool.coverage_start for state in members)
                )
                end = min(
                    end,
                    max(
                        (state.effective_to - timedelta(days=1))
                        if state.effective_to
                        else pool.coverage_end
                        for state in members
                    ),
                )
        for pool in pools.values():
            for role in ("valuation_market", "calendar", "benchmark_market"):
                binding = pool.binding(role)
                start, end = max(start, binding.coverage_start), min(end, binding.coverage_end)
        chosen = selection.investment.selection
        visible = frozenset(
            s.security_sid
            for s in investment.asset_states
            if s.population_available
            and (chosen.mode == "all_pool" or s.security_key in chosen.subject_keys)
        )
        sessions = _pool_sessions(
            self.pools,
            investment,
            data_root=self.data_root,
            visible=visible,
            coverage_start=start,
            coverage_end=end,
        )
        if not sessions:
            raise ValueError("framework_history_insufficient")
        end = min(end, sessions[-1])
        # A revision can include many assets with different inception dates.
        # Its envelope is not evidence that this environment's benchmark is priced.
        environment = resolve_market_execution_environment(
            investment.runtime_scope(visible_security_sids=visible)
        )
        benchmark = self.pools.load_dataset(
            investment,
            role=environment.benchmark_dataset_role,
            data_root=self.data_root,
            start=start,
            end=end,
            reference_security_key=environment.benchmark_subject_security_key,
            enforce_asset_state=False,
        )
        valid_prices = pd.to_numeric(benchmark["close_adj"], errors="coerce")
        valid_benchmark_days = frozenset(
            pd.to_datetime(
                benchmark.loc[valid_prices.gt(0) & valid_prices.lt(float("inf")), "session_date"]
            ).dt.date
        )
        if not valid_benchmark_days:
            raise ValueError("framework_benchmark_has_no_valid_prices")
        end = min(end, max(valid_benchmark_days))
        definitions = {f.definition_id: f for f in load_factor_registry().definitions}
        try:
            history = max(
                definitions[f.definition_id].history.input_history_sessions
                for b in selection.branches
                for f in b.signals.factors
            )
        except KeyError as error:
            raise ValueError("framework_factor_unknown") from error
        quality = current_research_method_registry().experiment_window_policy.quality_floor
        timelines = []

        def qualify(
            pool: ResolvedAssetPool,
            selected: SubjectSelection,
            factor_history: int,
            model_history: int,
            population: int,
        ) -> None:
            sids = tuple(
                {
                    m.security_sid
                    for m in pool.asset_states
                    if m.population_available
                    and (selected.mode == "all_pool" or m.security_key in selected.subject_keys)
                }
            )
            if selected.mode == "all_pool":
                timeline = build_dynamic_pool_eligibility(
                    pool,
                    sessions=sessions,
                    security_sids=sids,
                    factor_history_sessions=factor_history,
                    model_readiness_sessions=model_history,
                    minimum_strategy_population=population,
                    minimum_factor_coverage_ratio=float(quality.minimum_factor_coverage_ratio),
                    minimum_member_coverage_ratio=float(
                        quality.historical_membership_population_floor_ratio
                    )
                    if pool.membership_mode in {"historical_membership", "reconstructed", "pit"}
                    else 0.0,
                )
            else:
                timeline = build_strict_subset_eligibility(
                    pool,
                    sessions=sessions,
                    security_sids=sids,
                    factor_history_sessions=factor_history,
                    model_readiness_sessions=model_history,
                    minimum_strategy_population=population,
                    minimum_factor_coverage_ratio=float(quality.minimum_factor_coverage_ratio),
                )
            timelines.append(timeline.start_qualified)

        # K is a target count, not a minimum research-population admission gate.
        # The selector discloses any shortfall and uses the eligible count.
        population = 1
        qualify(investment, selection.investment.selection, 0, 0, population)
        for configured_branch in selection.branches:
            model_history = (
                configured_branch.rule.minimum_reference_observations
                if configured_branch.framework == "timing"
                else _model_readiness_sessions(
                    ModelRunRequest(
                        "framework-readiness",
                        configured_branch.signals.model.family_key,
                        tuple(f.signal_key for f in configured_branch.signals.factors),
                        target_key=configured_branch.signals.model.target_key,
                        training_preset_key=configured_branch.signals.model.training_preset_key,
                    )
                )
            )
            for configured_source in configured_branch.signals.sources:
                source_history = max(
                    definitions[f.definition_id].history.input_history_sessions
                    for f in configured_branch.signals.factors
                    if f.source_key == configured_source.source_key
                )
                qualify(
                    pools[configured_source.activation_channel],
                    configured_source.selection,
                    source_history,
                    model_history,
                    1,
                )
        from style_rotation.experiment.window import resolve_readiness_window

        window, result_days = resolve_readiness_window(
            sessions=sessions,
            start_qualified=tuple(timelines),
            benchmark_days=valid_benchmark_days,
            factor_history_sessions=history,
            history_start=start,
            coverage_end=end,
            requested_start=draft.start,
            requested_end=draft.end,
        )
        return window, pools, tuple(result_days)

    def window(self, draft: FrameworkDraft) -> FrameworkWindow:
        from style_rotation.product.run_revision import candidate_inputs

        engine = getattr(self.pools, "_engine", None) if self.unified_inputs else None
        configuration = {"framework_selection": draft.selection.model_dump(mode="json")}
        before = (
            candidate_inputs(engine, unified=True, configuration=configuration)
            if engine is not None
            else None
        )
        result = self._window_ready(draft)
        if engine is not None and before != candidate_inputs(
            engine, unified=True, configuration=configuration
        ):
            raise ValueError("framework_inputs_changed_during_window")
        return result

    def _window_ready(self, draft: FrameworkDraft) -> FrameworkWindow:
        window, _, _ = self._resolve_window(draft)
        return FrameworkWindow(
            start=window.first_decision_session,
            end=window.result_end_session,
            history_start=window.input_history_start,
        )

    def compile_unified(self, draft: FrameworkDraft, *, actor: str) -> FrameworkCompiled:
        """Candidate entry: automatically pin all supported declared inputs."""
        from style_rotation.product.run_revision import candidate_inputs

        engine = getattr(self.pools, "_engine", None)
        if engine is None:  # In-memory immutable adapters have no mutable database heads.
            return self._compile_unified_ready(draft, actor=actor)
        configuration = {"framework_selection": draft.selection.model_dump(mode="json")}
        before = candidate_inputs(engine, unified=True, configuration=configuration)
        result = self._compile_unified_ready(draft, actor=actor)
        after = candidate_inputs(engine, unified=True, configuration=configuration)
        if before != after:
            raise ValueError("framework_inputs_changed_during_compile")
        return result

    def _compile_unified_ready(self, draft: FrameworkDraft, *, actor: str) -> FrameworkCompiled:
        from style_rotation.experiment.framework_snapshot import build_framework_snapshot

        if isinstance(draft.selection, FactorExperimentSelection):
            from style_rotation.experiment.factor_session import compile_owned

            return compile_owned(self, draft, actor=actor, unified=True)
        snapshot, resolved_window = build_framework_snapshot(self, draft, with_window=True)
        return self.compile(
            draft, actor=actor, input_snapshot=snapshot, _admitted_window=resolved_window
        )

    def compile(
        self,
        draft: FrameworkDraft,
        *,
        actor: str,
        input_snapshot: FrameworkInputSnapshot | None = None,
        _admitted_window=None,
    ) -> FrameworkCompiled:
        if self.unified_inputs and input_snapshot is None:
            return self.compile_unified(draft, actor=actor)
        if isinstance(draft.selection, FactorExperimentSelection):
            if input_snapshot is not None:
                raise ValueError("factor_owned_snapshot_requires_dependency_adapter")
            from style_rotation.experiment.factor_session import compile_owned

            return compile_owned(self, draft, actor=actor)
        window, pools, result_days = (
            _admitted_window
            if _admitted_window is not None
            else self._resolve_window(draft, input_snapshot=input_snapshot)
        )
        selection = draft.selection
        investment = pools[selection.investment.activation_channel]
        start, end = window.input_history_start, window.result_end_session
        snapshot = input_snapshot or FrameworkInputSnapshot(tuple(pools.values()))
        resolved = self.resolver.resolve(selection, window=window, snapshot=snapshot)
        request_fingerprint = sha256_hexdigest(
            {
                "draft": draft.model_dump(mode="json"),
                "inputs": resolved.fingerprint,
                "window": window,
            }
        )
        with self.lock:
            existing = next(
                (
                    p
                    for p in self.plans.values()
                    if p.owner == actor and p.request_fingerprint == request_fingerprint
                ),
                None,
            )
            if existing is not None:
                return existing.compiled
        prepared_inputs = None
        window_notes: list[str] = []
        # Use the same materialization, alignment and model output as execution.
        # No NAV is computed during preview; never hide incomplete eligible scores.
        if any(b.framework == "cross_sectional" for b in selection.branches):
            prepared_inputs = submit_measured(
                self.lane,
                prepare_framework_execution,
                selection,
                window=window,
                resolver=self.resolver,
                contexts=self.contexts,
                factors=self.factors,
                signals=self.signals,
                maximum_signal_age=timedelta(days=draft.maximum_signal_age_days),
                resolved_inputs=resolved,
            ).result()
            gaps = cross_sectional_coverage_gaps(
                selection, prepared_inputs.investment, prepared_inputs.scores
            )
            if DURABLE_TERMINAL_DATE.get() is not None:
                gaps = tuple(d for d in gaps if d < DURABLE_TERMINAL_DATE.get())
            if gaps:
                complete_days = [d for d in result_days if d > gaps[-1]]
                if len(complete_days) < 2:
                    raise ValueError(f"framework_signal_coverage_incomplete_at_end:{gaps[-1]}")
                if draft.start is not None:
                    raise ValueError(
                        f"framework_window_outside_ready_coverage:{complete_days[0]}:{end}"
                    )
                window_notes.append(
                    f"历史信号在 {gaps[-1]} 及更早日期存在覆盖缺口，"
                    "默认区间从后续完整交易日开始；缺失信号未填充。"
                )
                result_days = tuple(complete_days)
                window = replace(
                    window,
                    requested_start=result_days[0],
                    first_model_prediction_session=result_days[0],
                    first_decision_session=result_days[0],
                    first_execution_session=result_days[1],
                )
                resolved = self.resolver.resolve(selection, window=window, snapshot=snapshot)
        # Detect publication while compiling; execution uses the exact resolved revisions.
        for resolved_branch in resolved.branches:
            for resolved_source in resolved_branch.sources:
                if (
                    resolved_source.context.asset_pool_revision_id
                    != pools[resolved_source.context.activation_channel].asset_pool_revision_id
                ):
                    raise ValueError("framework_source_changed_during_compile")
        if resolved.investment.asset_pool_revision_id != investment.asset_pool_revision_id:
            raise ValueError("framework_investment_changed_during_compile")
        fingerprint = sha256_hexdigest(
            {
                "draft": draft.model_dump(mode="json"),
                "inputs": resolved.fingerprint,
                "window": window,
            }
        )
        compiled = FrameworkCompiled(
            compiled_id=uuid4(),
            fingerprint=fingerprint,
            start=result_days[0],
            end=result_days[-1],
            history_start=start,
            branch_count=len(selection.frequency_pairs()) * 2,
            selection=selection,
            window_notes=window_notes,
        )
        with self.lock:
            for existing in self.plans.values():
                if existing.owner == actor and existing.compiled.fingerprint == fingerprint:
                    return existing.compiled
            if len(self.plans) >= 64:
                raise ValueError("framework_session_capacity_release_finished_tasks")
            self.plans[compiled.compiled_id] = _Plan(
                actor,
                draft.model_copy(deep=True),
                compiled,
                window,
                resolved,
                request_fingerprint,
                prepared_inputs
                if prepared_inputs is not None
                and prepared_inputs.investment.context.run_context_id
                == resolved.investment.run_context_id
                else None,
            )
        return compiled

    def _plan(self, plan_id: UUID, actor: str) -> _Plan:
        plan = self.plans.get(plan_id)
        if plan is None or plan.owner != actor:
            raise LookupError("framework_session_expired")
        return plan

    @property
    def results(self) -> dict[UUID, FrameworkExperimentResult]:
        with self.lock:
            return {
                tid: value
                for tid in self.task_plans
                if (value := self.scheduler.get(tid).result) is not None
            }

    def submit(self, request: FrameworkSubmit, *, actor: str) -> FrameworkTask:
        with self.lock:
            plan = self._plan(request.compiled_id, actor)
            key = (actor, request.submission_key)
            if key in self.submissions:
                tid = self.submissions[key]
                if self.task_plans[tid] != request.compiled_id:
                    raise ExperimentRuntimeError("framework_submission_key_conflict")
                return self.get(tid, actor=actor)
            # Automatic windows follow published inputs until submission. Once a task
            # exists, the idempotent branch above preserves its original evidence.
            if plan.draft.start is None or plan.draft.end is None:
                contexts = (
                    plan.resolved.investment,
                    *(
                        source.context
                        for branch in plan.resolved.branches
                        for source in branch.sources
                    ),
                    *plan.owned_contexts,
                )
                for context in contexts:
                    if context.unified_valuation:
                        self.contexts.require_current_unified_inputs(context)
                    current = self.pools.resolve(
                        profile="research_backtest", activation_channel=context.activation_channel
                    )
                    if context.compact_evidence_identity:
                        from style_rotation.experiment.compatibility_dependencies import (
                            compatibility_dependencies,
                        )

                        frozen = self.pools.resolve(
                            profile="research_backtest",
                            activation_channel=context.activation_channel,
                            asset_pool_revision_id=context.asset_pool_revision_id,
                        )
                        roles = {b.dataset_role for b in context.dataset_bindings}
                        securities = {str(s) for s in context.available_security_sids}
                        changed = compatibility_dependencies(
                            current, securities=securities, roles=roles
                        ) != compatibility_dependencies(frozen, securities=securities, roles=roles)
                    else:
                        changed = current.asset_pool_revision_id != context.asset_pool_revision_id
                    if changed:
                        raise ExperimentRuntimeError(
                            "framework_automatic_window_inputs_changed_recompile"
                        )
            if len(self.task_plans) >= 32:
                raise ExperimentRuntimeError("framework_task_capacity_release_finished_tasks")
            tid = uuid4()
            self.task_plans[tid] = request.compiled_id
            self.submissions[key] = tid
            self.scheduler.submit(_ExecutionPlan(tid, plan))
            return self.get(tid, actor=actor)

    def get(self, task_id: UUID, *, actor: str) -> FrameworkTask:
        with self.lock:
            compiled_id = self.task_plans.get(task_id)
            if compiled_id is None:
                raise LookupError("framework_session_expired")
            plan = self._plan(compiled_id, actor)
            snapshot = self.scheduler.get(task_id)
            event = snapshot.events[-1] if snapshot.events else None
            result = snapshot.result
            return FrameworkTask(
                task_id=task_id,
                compiled_id=compiled_id,
                status=snapshot.status,
                stage=event.stage_key if event else snapshot.status,
                completed_units=(
                    plan.compiled.branch_count
                    if snapshot.status == "completed"
                    else event.completed_units
                    if event
                    else 0
                ),
                total_units=event.total_units if event else plan.compiled.branch_count,
                updated_at=snapshot.updated_at,
                submitted_at=snapshot.submitted_at,
                revision=snapshot.revision,
                attempt_count=snapshot.attempt_count,
                maximum_attempts=snapshot.maximum_attempts,
                retry_available=snapshot.retry_available,
                cancellation_requested=snapshot.cancellation_requested,
                result_available=bool(result and result.backtests),
                successful_branch_count=len(result.backtests) if result else 0,
                failed_branch_count=len(result.branch_failures) if result else 0,
                product_promotion_allowed=snapshot.promotion_allowed,
                failure=_failure_response(snapshot.failure),
                error=public_diagnostic_summary(snapshot.error),
            )

    def task_detail(self, task_id: UUID, *, actor: str) -> FrameworkTaskDetail:
        task = self.get(task_id, actor=actor)
        plan = self._plan(task.compiled_id, actor)
        snapshot = self.scheduler.get(task_id)
        stages = task_stage_diagnostics(snapshot)
        return FrameworkTaskDetail(
            task=task,
            prepared_inputs_reused=plan.prepared is not None,
            events=[
                CurrentExperimentProgressEvent(
                    experiment_run_id=e.experiment_run_id,
                    stage_key=e.stage_key,
                    completed_units=e.completed_units,
                    total_units=e.total_units,
                    status=e.status,
                    updated_at=e.updated_at,
                )
                for e in snapshot.events
            ],
            configuration=plan.draft,
            compiled=plan.compiled,
            stages=[_stage_response(s) for s in stages],
            attempts=[
                _attempt_response(a, live_stages=stages if a.status == "running" else None)
                for a in snapshot.attempts
            ],
            branch_failures=[
                {
                    "cross_frequency": f.cross_frequency,
                    "timing_frequency": f.timing_frequency,
                    "cost_profile": f.cost_profile,
                    "stage": f.stage,
                    "error_type": f.error_type,
                    "summary": public_diagnostic_summary(f.summary),
                    "occurred_at": f.occurred_at,
                }
                for f in snapshot.result.branch_failures
            ]
            if snapshot.result
            else [],
        )

    def cancel(self, task_id: UUID, *, actor: str) -> FrameworkTask:
        with self.lock:
            self.get(task_id, actor=actor)
            self.scheduler.cancel(task_id)
            return self.get(task_id, actor=actor)

    def retry(self, task_id: UUID, *, actor: str) -> FrameworkTask:
        with self.lock:
            self.get(task_id, actor=actor)
            self.scheduler.retry(task_id)
            return self.get(task_id, actor=actor)

    def release_compilation(self, compiled_id: UUID, *, actor: str) -> None:
        with self.lock:
            plan = self._plan(compiled_id, actor)
            if compiled_id in self.task_plans.values():
                raise ExperimentRuntimeError("framework_compilation_has_task_references")
            self.plans.pop(compiled_id)
            remaining = {cid for p in self.plans.values() for cid in _context_ids(p)}
            for cid in _context_ids(plan) - remaining:
                self.contexts.evict_required_inputs(cid)

    def release(self, task_id: UUID, *, actor: str) -> None:
        with self.lock:
            task = self.get(task_id, actor=actor)
            self.scheduler.release(task_id)
            self.task_plans.pop(task_id)
            self.submissions = {k: v for k, v in self.submissions.items() if v != task_id}
            if task.compiled_id not in self.task_plans.values():
                self.release_compilation(task.compiled_id, actor=actor)

    def result(self, task_id: UUID, *, actor: str) -> FrameworkResultSummary:
        task = self.get(task_id, actor=actor)
        if task.status not in {"completed", "incomplete"}:
            raise ExperimentRuntimeError("framework_result_not_available")
        result = self.results[task_id]
        frequencies = {t.plan.fingerprint: t for t in result.targets}
        paths = []
        for path, evaluation in zip(result.backtests, result.evaluations, strict=True):
            full = evaluation.metrics.loc[evaluation.metrics.window_key == "full_history"]
            values = {r.metric_key: r.value for r in full.itertuples() if r.scope == "strategy"}
            reasons = {
                r.metric_key: str(r.reason_code)
                for r in full.itertuples()
                if r.scope == "strategy" and r.reason_code is not None
            }
            nav = path.daily_path.net_nav
            target = frequencies[path.target_plan.fingerprint]
            paths.append(
                FrameworkPathSummary(
                    result_id=path.request.experiment_run_id,
                    cross_frequency=target.cross_sectional_frequency,
                    timing_frequency=target.timing_frequency,
                    cost_profile=path.request.cost_profile_key,
                    total_return=float(nav.iloc[-1] - 1),
                    cagr=_finite_metric(values.get("cagr")),
                    sharpe_ratio=_finite_metric(values.get("sharpe_ratio")),
                    metric_reasons=reasons,
                    maximum_drawdown=_finite_metric(values.get("maximum_drawdown")),
                    sessions=len(nav),
                    target_fingerprint=target.plan.fingerprint,
                )
            )
        return FrameworkResultSummary(
            task_id=task_id, input_fingerprint=result.input_fingerprint, paths=paths
        )

    def _path(
        self,
        task_id: UUID,
        result_id: UUID,
        *,
        actor: str,
    ) -> tuple[InvestmentBacktestResult, EvaluationRuntimeResult, FrameworkTargetResult, _Plan]:
        task = self.get(task_id, actor=actor)
        if task.status not in {"completed", "incomplete"}:
            raise ExperimentRuntimeError("framework_result_not_available")
        result = self.results[task_id]
        for path, evaluation in zip(result.backtests, result.evaluations, strict=True):
            if path.request.experiment_run_id == result_id:
                target = next(
                    t for t in result.targets if t.plan.fingerprint == path.target_plan.fingerprint
                )
                return path, evaluation, target, self.plans[task.compiled_id]
        raise LookupError("framework_result_unknown")

    def detail(
        self,
        task_id: UUID,
        result_id: UUID,
        *,
        actor: str,
        max_points: int = 600,
    ) -> FrameworkPathDetail:
        from style_rotation.api.result_performance import performance_response

        path, evaluation, target, plan = self._path(task_id, result_id, actor=actor)
        daily = path.daily_path
        stats = CurrentExperimentExecutionStats(
            session_count=len(daily),
            decision_count=len(path.target_plan.decisions),
            trade_count=len(path.trades),
            unique_traded_security_count=path.trades.security_sid.nunique()
            if len(path.trades)
            else 0,
            input_panel_reused=False,
            gross_path_reused=False,
        )
        return FrameworkPathDetail(
            task_id=task_id,
            result_id=result_id,
            evaluation_id=evaluation.evaluation_id,
            evaluation_fingerprint=evaluation.evaluation_fingerprint,
            methodology_key=evaluation.methodology_key,
            performance=performance_response(daily, evaluation, stats, max_points=max_points),
            configuration=plan.draft,
            provenance=_provenance(plan, detailed=False),
            execution_summary={
                "mean_one_way_turnover": float(daily.one_way_turnover.mean()),
                "sum_transaction_cost_fraction": float(daily.transaction_cost_fraction.sum()),
                "mean_achieved_risk_weight": float(daily.achieved_risk_weight.mean()),
                "frozen_sessions": int((daily.frozen_position_count > 0).sum()),
                "shortfall_sessions": int((daily.execution_shortfall_count > 0).sum()),
                "unknown_status_sessions": int(daily.unknown_status_held_sids.notna().sum())
                if "unknown_status_held_sids" in daily
                else 0,
            },
            targets=_target_records(path.target_plan.decisions[-50:]),
            timing_trace=_records(target.trace.tail(50)),
            recent_trades=_records(path.trades.tail(50)),
            total_targets=len(path.target_plan.decisions),
            total_timing_rows=len(target.trace),
        )

    def common_evidence(self, task_id: UUID, *, actor: str) -> dict[str, object]:
        task = self.get(task_id, actor=actor)
        return _provenance(self._plan(task.compiled_id, actor))

    def evidence(
        self, task_id: UUID, result_id: UUID, *, actor: str, include_provenance: bool = True
    ) -> FrameworkEvidence:
        path, evaluation, target, plan = self._path(task_id, result_id, actor=actor)
        return FrameworkEvidence(
            task_id=task_id,
            result_id=result_id,
            evaluation_id=evaluation.evaluation_id,
            evaluation_fingerprint=evaluation.evaluation_fingerprint,
            methodology_key=evaluation.methodology_key,
            configuration=plan.draft,
            provenance=_provenance(plan) if include_provenance else {},
            windows=_records(evaluation.windows),
            metrics=_records(evaluation.metrics),
            trades=_records(path.trades),
            holdings=_records(path.holdings),
            daily_path=_records(path.daily_path),
            targets=_target_records(path.target_plan.decisions),
            timing_trace=_records(target.trace),
        )


def _finite_metric(value: float | None) -> float | None:
    import math

    return float(value) if value is not None and math.isfinite(value) else None


def _records(frame: pd.DataFrame) -> list[dict[str, object]]:
    return cast(
        list[dict[str, object]], json.loads(frame.to_json(orient="records", date_format="iso"))
    )


def _target_records(decisions: tuple[TimingTargetDecision, ...]) -> list[dict[str, object]]:
    return [
        {
            "decision_session": str(d.decision_session),
            "execution_session": str(d.execution_session),
            "base_decision_session": str(d.parent_decision_session),
            "base_changed": d.parent_changed,
            "timing_changed": d.timing_changed,
            "exposure": str(d.target.risk_scalar),
            "cash_weight": str(d.target.cash_weight),
            "asset_weights": {sid: str(w) for sid, w in d.target.asset_weights},
        }
        for d in decisions
    ]


def _provenance(plan: _Plan, *, detailed=True) -> dict[str, object]:
    context = plan.resolved.investment
    environment = current_research_method_registry().market_environment(
        context.market_execution_environment_key
    )
    document = {
        "schema": "framework_provenance.v2" if detailed else "framework_provenance_summary.v1",
        "compiled_fingerprint": plan.compiled.fingerprint,
        "maintenance_stop_before": plan.maintenance_stop_before,
        "resolved_input_fingerprint": plan.resolved.fingerprint,
        "run_context_id": context.run_context_id,
        "benchmark_policy": environment.benchmark_policy_key,
        "benchmark_security": environment.benchmark_subject_security_key,
        "cash_policy": environment.uninvested_cash_policy_key,
        "risk_free_policy": "zero_return_cash",
        "sharpe_sessions_per_year": 252,
        "cagr_calendar_days_per_year": 365.2425,
        "window_baseline_policy": "previous_session_carry_in",
    }
    if detailed:
        document.update(
            investment_context=context.evidence_document(),
            factor_contexts=[c.evidence_document() for c in plan.owned_contexts],
            source_contexts=[
                dict(
                    framework=b.framework,
                    source_key=source.source_key,
                    context=source.context.evidence_document(),
                )
                for b in plan.resolved.branches
                for source in b.sources
            ],
        )
    else:
        document.update(
            full_evidence_available=True,
            factor_context_ids=[c.run_context_id for c in plan.owned_contexts],
            source_context_ids=[
                s.context.run_context_id for b in plan.resolved.branches for s in b.sources
            ],
        )
    from pydantic_core import to_jsonable_python

    return to_jsonable_python(document, fallback=str)


def _context_ids(plan: _Plan) -> set[str]:
    return {
        plan.resolved.investment.run_context_id,
        *(c.run_context_id for c in plan.owned_contexts),
        *(
            source.context.run_context_id
            for branch in plan.resolved.branches
            for source in branch.sources
        ),
    }
