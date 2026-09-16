"""Session-owned framework plans; shared experiment lane and WP3 execution."""

from __future__ import annotations

import json
import logging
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
from style_rotation.api.schemas import CurrentExperimentExecutionStats, CurrentExperimentPerformance
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.catalog.strategy_framework import (
    FrameworkExperimentSelection,
    Frequency,
    SubjectSelection,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.core.contract_types import StrictModel
from style_rotation.data.asset_pool import AssetPoolService, ResolvedAssetPool
from style_rotation.experiment.asset_eligibility import (
    build_dynamic_pool_eligibility,
    build_strict_subset_eligibility,
)
from style_rotation.experiment.backtest_runtime import InvestmentBacktestResult
from style_rotation.experiment.compilation import _model_readiness_sessions, _pool_sessions
from style_rotation.experiment.evaluation_runtime import EvaluationRuntimeResult
from style_rotation.experiment.framework_inputs import (
    FrameworkInputResolver,
    ResolvedFrameworkInputs,
)
from style_rotation.experiment.framework_runtime import (
    FrameworkExperimentResult,
    prepare_framework_execution,
    run_framework_experiment,
)
from style_rotation.experiment.run_context import ResolvedRunWindow, RunContextService
from style_rotation.experiment.runtime import ExperimentRuntimeError
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.materialization import FactorMaterializationService
from style_rotation.model.runtime import ModelRunRequest
from style_rotation.signal.materialization import SignalMaterializationService
from style_rotation.strategy.framework_runtime import (
    FrameworkTargetResult,
    cross_sectional_coverage_gaps,
)
from style_rotation.strategy.market_timing import TimingTargetDecision


class FrameworkDraft(StrictModel):
    selection: FrameworkExperimentSelection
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
    selection: FrameworkExperimentSelection
    window_notes: list[str] = Field(default_factory=list)


class FrameworkSubmit(StrictModel):
    compiled_id: UUID
    submission_key: UUID


class FrameworkTask(StrictModel):
    task_id: UUID
    compiled_id: UUID
    status: Literal["queued", "running", "completed", "failed", "cancelled"]
    stage: str
    completed_units: int
    total_units: int
    updated_at: datetime
    error: str | None = None
    cancellation_requested: bool = False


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
    ) -> None:
        self.pools, self.contexts, self.factors, self.signals = pools, contexts, factors, signals
        self.data_root, self.lane = data_root, execution_lane
        self.resolver = FrameworkInputResolver(pools, contexts)
        self.lock = threading.RLock()
        self.plans: dict[UUID, _Plan] = {}
        self.tasks: dict[UUID, FrameworkTask] = {}
        self.results: dict[UUID, FrameworkExperimentResult] = {}
        self.submissions: dict[tuple[str, UUID], UUID] = {}

    def _resolve_window(
        self, draft: FrameworkDraft
    ) -> tuple[ResolvedRunWindow, dict[str, ResolvedAssetPool], tuple[date, ...]]:
        selection = draft.selection
        channels = {
            selection.investment.activation_channel,
            *(s.activation_channel for b in selection.branches for s in b.signals.sources),
        }
        pools = {
            key: self.pools.resolve(profile="research_backtest", activation_channel=key)
            for key in sorted(channels)
        }
        investment = pools[selection.investment.activation_channel]
        start = max(p.coverage_start for p in pools.values())
        end = min(p.coverage_end for p in pools.values())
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

        population = max(
            (b.top_k for b in selection.branches if b.framework == "cross_sectional"), default=1
        )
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
        ready_index = next(
            (i for i in range(len(sessions)) if all(t[i] for t in timelines)), len(sessions)
        )
        if ready_index + 1 >= len(sessions):
            raise ValueError("framework_history_insufficient")
        requested_start = draft.start or sessions[ready_index]
        requested_end = draft.end or end
        if requested_start < sessions[ready_index] or requested_end > end:
            raise ValueError(
                f"framework_window_outside_ready_coverage:{sessions[ready_index]}:{end}"
            )
        result_days = [s for s in sessions if requested_start <= s <= requested_end]
        if len(result_days) < 2:
            raise ValueError("framework_window_needs_two_sessions")
        window = ResolvedRunWindow(
            requested_start=requested_start,
            requested_end=requested_end,
            input_history_start=start,
            first_factor_ready_session=sessions[history],
            first_model_prediction_session=result_days[0],
            first_decision_session=result_days[0],
            first_execution_session=result_days[1],
            last_valid_decision_session=result_days[-2],
            last_valid_execution_session=result_days[-1],
            result_end_session=result_days[-1],
        )
        return window, pools, tuple(result_days)

    def window(self, draft: FrameworkDraft) -> FrameworkWindow:
        window, _, _ = self._resolve_window(draft)
        return FrameworkWindow(
            start=window.first_decision_session,
            end=window.result_end_session,
            history_start=window.input_history_start,
        )

    def compile(self, draft: FrameworkDraft, *, actor: str) -> FrameworkCompiled:
        window, pools, result_days = self._resolve_window(draft)
        selection = draft.selection
        investment = pools[selection.investment.activation_channel]
        start, end = window.input_history_start, window.result_end_session
        resolved = self.resolver.resolve(selection, window=window)
        window_notes: list[str] = []
        # Use the same materialization, alignment and model output as execution.
        # No NAV is computed during preview; never hide incomplete eligible scores.
        if any(b.framework == "cross_sectional" for b in selection.branches):
            prepared_inputs = self.lane.submit(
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
                resolved = self.resolver.resolve(selection, window=window)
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
            self.plans[compiled.compiled_id] = _Plan(actor, draft, compiled, window, resolved)
        return compiled

    def _plan(self, plan_id: UUID, actor: str) -> _Plan:
        plan = self.plans.get(plan_id)
        if plan is None or plan.owner != actor:
            raise LookupError("framework_session_expired")
        return plan

    def submit(self, request: FrameworkSubmit, *, actor: str) -> FrameworkTask:
        with self.lock:
            plan = self._plan(request.compiled_id, actor)
            key = (actor, request.submission_key)
            if key in self.submissions:
                task = self.tasks[self.submissions[key]]
                if task.compiled_id != request.compiled_id:
                    raise ExperimentRuntimeError("framework_submission_key_conflict")
                return task
            if len(self.tasks) >= 32:
                raise ExperimentRuntimeError("framework_task_capacity_release_finished_tasks")
            task = FrameworkTask(
                task_id=uuid4(),
                compiled_id=request.compiled_id,
                status="queued",
                stage="queued",
                completed_units=0,
                total_units=plan.compiled.branch_count,
                updated_at=datetime.now(UTC),
            )
            self.tasks[task.task_id] = task
            self.submissions[key] = task.task_id
            self.lane.submit(self._run, task.task_id, plan)
            return task

    def get(self, task_id: UUID, *, actor: str) -> FrameworkTask:
        with self.lock:
            task = self.tasks.get(task_id)
            if task is None:
                raise LookupError("framework_session_expired")
            self._plan(task.compiled_id, actor)
            return task

    def cancel(self, task_id: UUID, *, actor: str) -> FrameworkTask:
        with self.lock:
            task = self.get(task_id, actor=actor)
            if task.status in ("queued", "running"):
                task = task.model_copy(
                    update={"cancellation_requested": True, "updated_at": datetime.now(UTC)}
                )
                self.tasks[task_id] = task
            return task

    def release(self, task_id: UUID, *, actor: str) -> None:
        with self.lock:
            task = self.get(task_id, actor=actor)
            if task.status in ("queued", "running"):
                raise ExperimentRuntimeError("running_framework_task_cannot_be_released")
            self.tasks.pop(task_id)
            self.results.pop(task_id, None)
            self.submissions = {k: v for k, v in self.submissions.items() if v != task_id}
            if not any(t.compiled_id == task.compiled_id for t in self.tasks.values()):
                self.plans.pop(task.compiled_id, None)

    def _run(self, task_id: UUID, plan: _Plan) -> None:
        def progress(stage: str, done: int, total: int) -> None:
            with self.lock:
                task = self.tasks[task_id]
                if task.cancellation_requested:
                    raise InterruptedError("framework_cancelled")
                self.tasks[task_id] = task.model_copy(
                    update={
                        "status": "running",
                        "stage": stage,
                        "completed_units": done,
                        "total_units": total,
                        "updated_at": datetime.now(UTC),
                    }
                )

        try:
            result = run_framework_experiment(
                plan.draft.selection,
                window=plan.window,
                resolver=self.resolver,
                contexts=self.contexts,
                factors=self.factors,
                signals=self.signals,
                maximum_signal_age=timedelta(days=plan.draft.maximum_signal_age_days),
                resolved_inputs=plan.resolved,
                on_progress=progress,
            )
            with self.lock:
                if self.tasks[task_id].cancellation_requested:
                    raise InterruptedError("framework_cancelled")
                self.results[task_id] = result
                self.tasks[task_id] = self.tasks[task_id].model_copy(
                    update={
                        "status": "completed",
                        "stage": "completed",
                        "updated_at": datetime.now(UTC),
                    }
                )
        except Exception as error:
            logging.getLogger(__name__).exception("Framework experiment %s ended", task_id)
            with self.lock:
                self.tasks[task_id] = self.tasks[task_id].model_copy(
                    update={
                        "status": "cancelled" if isinstance(error, InterruptedError) else "failed",
                        "error": public_diagnostic_summary(str(error)) or type(error).__name__,
                        "updated_at": datetime.now(UTC),
                    }
                )

    def result(self, task_id: UUID, *, actor: str) -> FrameworkResultSummary:
        task = self.get(task_id, actor=actor)
        if task.status != "completed":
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
        if task.status != "completed":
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
            provenance=_provenance(plan),
            execution_summary={
                "mean_one_way_turnover": float(daily.one_way_turnover.mean()),
                "sum_transaction_cost_fraction": float(daily.transaction_cost_fraction.sum()),
                "mean_achieved_risk_weight": float(daily.achieved_risk_weight.mean()),
                "frozen_sessions": int((daily.frozen_position_count > 0).sum()),
                "shortfall_sessions": int((daily.execution_shortfall_count > 0).sum()),
            },
            targets=_target_records(path.target_plan.decisions[-50:]),
            timing_trace=_records(target.trace.tail(50)),
            recent_trades=_records(path.trades.tail(50)),
            total_targets=len(path.target_plan.decisions),
            total_timing_rows=len(target.trace),
        )

    def evidence(self, task_id: UUID, result_id: UUID, *, actor: str) -> FrameworkEvidence:
        path, evaluation, target, plan = self._path(task_id, result_id, actor=actor)
        return FrameworkEvidence(
            task_id=task_id,
            result_id=result_id,
            evaluation_id=evaluation.evaluation_id,
            evaluation_fingerprint=evaluation.evaluation_fingerprint,
            methodology_key=evaluation.methodology_key,
            configuration=plan.draft,
            provenance=_provenance(plan),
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


def _provenance(plan: _Plan) -> dict[str, object]:
    context = plan.resolved.investment
    environment = current_research_method_registry().market_environment(
        context.market_execution_environment_key
    )
    return cast(
        dict[str, object],
        json.loads(
            json.dumps(
                {
                    "compiled_fingerprint": plan.compiled.fingerprint,
                    "resolved_input_fingerprint": plan.resolved.fingerprint,
                    "run_context_id": context.run_context_id,
                    "investment_context": context.identity_document(),
                    "source_contexts": [
                        {
                            "framework": branch.framework,
                            "source_key": source.source_key,
                            "context": source.context.identity_document(),
                        }
                        for branch in plan.resolved.branches
                        for source in branch.sources
                    ],
                    "benchmark_policy": environment.benchmark_policy_key,
                    "benchmark_security": environment.benchmark_subject_security_key,
                    "cash_policy": environment.uninvested_cash_policy_key,
                    "risk_free_policy": "zero_return_cash",
                    "sharpe_sessions_per_year": 252,
                    "cagr_calendar_days_per_year": 365.2425,
                    "window_baseline_policy": "previous_session_carry_in",
                },
                default=str,
            )
        ),
    )
