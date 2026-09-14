"""Session-owned framework plans; shared experiment lane and WP3 execution."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, model_validator

from style_rotation.api.errors import public_diagnostic_summary
from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection, Frequency
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.core.contract_types import StrictModel
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.experiment.compilation import _model_readiness_sessions, _pool_sessions
from style_rotation.experiment.framework_inputs import (
    FrameworkInputResolver,
    ResolvedFrameworkInputs,
)
from style_rotation.experiment.framework_runtime import (
    FrameworkExperimentResult,
    run_framework_experiment,
)
from style_rotation.experiment.run_context import ResolvedRunWindow, RunContextService
from style_rotation.experiment.runtime import ExperimentRuntimeError
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.materialization import FactorMaterializationService
from style_rotation.model.runtime import ModelRunRequest
from style_rotation.signal.materialization import SignalMaterializationService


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


class FrameworkCompiled(StrictModel):
    compiled_id: UUID
    fingerprint: str
    start: date
    end: date
    history_start: date
    branch_count: int
    selection: FrameworkExperimentSelection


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
    maximum_drawdown: float
    sessions: int
    target_fingerprint: str


class FrameworkResultSummary(StrictModel):
    task_id: UUID
    input_fingerprint: str
    paths: list[FrameworkPathSummary]


class FrameworkEvidence(StrictModel):
    task_id: UUID
    result_id: UUID
    # Long frames are requested one path at a time; no matrices in polling responses.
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

    def compile(self, draft: FrameworkDraft, *, actor: str) -> FrameworkCompiled:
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
        definitions = {f.definition_id: f for f in load_factor_registry().definitions}
        try:
            history = max(
                definitions[f.definition_id].history.input_history_sessions
                for b in selection.branches
                for f in b.signals.factors
            )
        except KeyError as error:
            raise ValueError("framework_factor_unknown") from error
        warmup = max(
            b.rule.minimum_reference_observations
            if b.framework == "timing"
            else _model_readiness_sessions(
                ModelRunRequest(
                    "framework-readiness",
                    b.signals.model.family_key,
                    tuple(f.signal_key for f in b.signals.factors),
                    target_key=b.signals.model.target_key,
                    training_preset_key=b.signals.model.training_preset_key,
                )
            )
            for b in selection.branches
        )
        ready_index = history + warmup
        if ready_index + 2 >= len(sessions):
            raise ValueError("framework_history_insufficient")
        requested_start = draft.start or max(sessions[ready_index], end - timedelta(days=365))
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
        for path in result.backtests:
            nav = path.daily_path.net_nav
            target = frequencies[path.target_plan.fingerprint]
            paths.append(
                FrameworkPathSummary(
                    result_id=path.request.experiment_run_id,
                    cross_frequency=target.cross_sectional_frequency,
                    timing_frequency=target.timing_frequency,
                    cost_profile=path.request.cost_profile_key,
                    total_return=float(nav.iloc[-1] - 1),
                    maximum_drawdown=float((nav / nav.cummax() - 1).min()),
                    sessions=len(nav),
                    target_fingerprint=target.plan.fingerprint,
                )
            )
        return FrameworkResultSummary(
            task_id=task_id, input_fingerprint=result.input_fingerprint, paths=paths
        )

    def evidence(self, task_id: UUID, result_id: UUID, *, actor: str) -> FrameworkEvidence:
        self.result(task_id, actor=actor)
        result = self.results[task_id]
        path = next((p for p in result.backtests if p.request.experiment_run_id == result_id), None)
        if path is None:
            raise LookupError("framework_result_unknown")
        target = next(
            t for t in result.targets if t.plan.fingerprint == path.target_plan.fingerprint
        )
        import json

        return FrameworkEvidence(
            task_id=task_id,
            result_id=result_id,
            daily_path=json.loads(path.daily_path.to_json(orient="records", date_format="iso")),
            targets=[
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
                for d in path.target_plan.decisions
            ],
            timing_trace=json.loads(target.trace.to_json(orient="records", date_format="iso")),
        )
