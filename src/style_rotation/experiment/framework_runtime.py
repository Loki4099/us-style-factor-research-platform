"""Programmatic independent/combined framework experiments on the shared engine."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

import numpy as np
import pandas as pd

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.catalog.strategy_framework import (
    FrameworkExperimentSelection,
    MappedOutput,
    ScalarOutput,
    StrategyBranch,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolProfile
from style_rotation.experiment.backtest_runtime import (
    BacktestRunRequest,
    InvestmentBacktestResult,
    run_investment_target_plan,
)
from style_rotation.experiment.evaluation_runtime import EvaluationRuntime, EvaluationRuntimeResult
from style_rotation.experiment.framework_inputs import (
    FrameworkInputResolver,
    FrameworkInputSnapshot,
    ResolvedFrameworkInputs,
    align_framework_features,
)
from style_rotation.experiment.run_context import (
    ResolvedRunContext,
    ResolvedRunInputs,
    ResolvedRunWindow,
    RunContextService,
)
from style_rotation.experiment.runtime import ExperimentCancelled, StageKey
from style_rotation.factor.data_access import CatalogFactorDataService, FactorDataPlan
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.materialization import FactorMaterializationService
from style_rotation.model.runtime import (
    ModelRuntimeResult,
    aggregate_deterministic_features,
    run_aligned_supervised_model,
)
from style_rotation.signal.materialization import SignalMaterializationService
from style_rotation.strategy.framework_runtime import (
    FrameworkTargetResult,
    build_framework_targets,
    daily_decision_calendar,
    eligible_subjects_on_session,
)


@dataclass(frozen=True)
class FrameworkBranchFailure:
    cross_frequency: str | None
    timing_frequency: str | None
    cost_profile: str
    stage: StageKey
    error_type: str
    summary: str
    occurred_at: datetime


@dataclass(frozen=True)
class FrameworkExperimentResult:
    input_fingerprint: str
    daily_scores: dict[str, pd.DataFrame]
    targets: tuple[FrameworkTargetResult, ...]
    backtests: tuple[InvestmentBacktestResult, ...]
    trained_models: dict[str, ModelRuntimeResult]
    evaluations: tuple[EvaluationRuntimeResult, ...]
    run_context_id: str
    branch_failures: tuple[FrameworkBranchFailure, ...] = ()

    @property
    def promotion_allowed(self) -> bool:
        if not self.backtests or self.branch_failures:
            return False
        return not any(
            "unknown_status_held_sids" in path.daily_path
            and path.daily_path["unknown_status_held_sids"]
            .fillna("")
            .astype(str)
            .str.len()
            .gt(0)
            .any()
            for path in self.backtests
        )


@dataclass(frozen=True)
class PreparedFrameworkExecution:
    investment: ResolvedRunInputs
    scores: dict[str, pd.DataFrame]
    identity: str
    trained_models: dict[str, ModelRuntimeResult]
    factor_contexts: tuple[ResolvedRunContext, ...] = ()


def factor_ready_subjects(
    inputs: ResolvedRunInputs, days: list[date], history: int
) -> dict[date, set[str]]:
    """Warm up from usable price history, independently of dated membership.

    Unified inputs retain their complete pinned calendar, including pre-entry
    observations. Membership/tradability is applied by the target consumer.
    Frozen legacy contexts retain their original compatibility semantics.
    """
    unified = getattr(inputs.context, "unified_investment", None)
    if unified is not None:
        if history < 0:
            raise ValueError("factor_history_is_negative")
        result = {day: set() for day in days}
        for item in unified.asset_inputs:
            usable = set(item.availability.usable_sessions)
            streak = 0
            sid = str(item.reference.security_sid)
            for day in unified.qualification.sessions:
                streak = streak + 1 if day in usable else 0
                if day in result and streak > history:
                    result[day].add(sid)
        return result
    counts: dict[str, int] = {}
    result = {}
    for day in days:
        active = eligible_subjects_on_session(inputs, day)
        counts = {sid: counts.get(sid, 0) + 1 for sid in active}
        result[day] = {sid for sid, count in counts.items() if count > history}
    return result


def prepare_framework_execution(
    selection: FrameworkExperimentSelection | FactorExperimentSelection,
    *,
    window: ResolvedRunWindow,
    resolver: FrameworkInputResolver,
    contexts: RunContextService,
    factors: FactorMaterializationService,
    signals: SignalMaterializationService,
    maximum_signal_age: timedelta,
    resolved_inputs: ResolvedFrameworkInputs | None = None,
    owned_data: CatalogFactorDataService | None = None,
    owned_plan: FactorDataPlan | None = None,
    input_snapshot: FrameworkInputSnapshot | None = None,
    profile: AssetPoolProfile = "research_backtest",
    on_progress: Callable[[str, int, int], None] | None = None,
) -> PreparedFrameworkExecution:
    if isinstance(selection, FactorExperimentSelection):
        from style_rotation.experiment.factor_execution import prepare_factor_execution

        if owned_data is None or resolved_inputs is not None:
            raise ValueError("factor_owned_execution_requires_own_data_plan")
        return prepare_factor_execution(
            selection,
            window=window,
            resolver=resolver,
            contexts=contexts,
            data=owned_data,
            pinned_plan=owned_plan,
            input_snapshot=input_snapshot,
            signals=signals,
            maximum_signal_age=maximum_signal_age,
            on_progress=on_progress,
            profile=profile,
        )
    selection = selection.model_copy(
        update={"branches": tuple(sorted(selection.branches, key=lambda b: b.framework))}
    )

    def progress(stage: str, done: int = 0, total: int = 1) -> None:
        if on_progress is not None:
            on_progress(stage, done, total)

    progress("resolve_inputs")
    resolved = resolved_inputs or resolver.resolve(selection, window=window)
    progress("materialize_signals")
    materialized = resolver.materialize(resolved, factors=factors, signals=signals)
    investment = getattr(contexts, "defer_required_inputs", contexts.load_required_inputs)(
        resolved.investment
    )
    calendar = daily_decision_calendar(investment)
    aligned = align_framework_features(
        resolved, materialized, decisions=calendar, maximum_age=maximum_signal_age
    )
    cutoffs = dict(zip(calendar.decision_id, calendar.cutoff_at, strict=True))
    definitions: dict[str, StrategyBranch] = {b.framework: b for b in selection.branches}
    scores = {}
    trained_models = {}
    investment_ids = {
        s.security_key: str(s.security_sid) for s in resolved.investment.security_asset_states
    }
    progress("model_scores")
    for branch in resolved.branches:
        definition = definitions[branch.framework]
        request = branch.model_request
        native_context = branch.sources[0].context
        native_inputs = getattr(contexts, "defer_required_inputs", contexts.load_required_inputs)(
            native_context
        )
        model = current_research_method_registry().model(request.family_key)
        parts = [
            aligned[(branch.framework, k)].set_index(["decision_id", "security_sid"])
            for k in definition.signals.model.ordered_signal_keys
        ]
        index = parts[0].index
        if any(not part.index.equals(index) for part in parts[1:]):
            raise ValueError("framework_model_feature_axes_differ")
        matrix = np.column_stack([part.value.to_numpy(dtype=float) for part in parts])
        frame = index.to_frame(index=False)
        known = pd.concat([p.known_at.reset_index(drop=True) for p in parts], axis=1).max(axis=1)
        frame["known_at"] = known.where(known.notna(), frame.decision_id.map(cutoffs))
        if model.execution_mode == "supervised":
            for column, signal_id in enumerate(request.ordered_signal_definition_ids):
                frame[signal_id] = matrix[:, column]
        else:
            frame["score"] = aggregate_deterministic_features(matrix, request)
        frame["security_sid"] = frame.security_sid.astype(str)
        eligible_by_day = {
            day: eligible_subjects_on_session(native_inputs, day) for day in calendar.decision_id
        }
        frame = frame.loc[
            [
                sid in eligible_by_day.get(day, set())
                for day, sid in zip(frame.decision_id, frame.security_sid, strict=True)
            ]
        ].copy()
        readiness = None
        if branch.framework == "cross_sectional":
            registry = {f.definition_id: f for f in load_factor_registry().definitions}
            days = list(calendar.decision_id)
            source_ready = []
            for source in branch.sources:
                history = max(
                    registry[f.definition_id].history.input_history_sessions
                    for f in definition.signals.factors
                    if f.source_key == source.source_key
                )
                source_ready.append(
                    factor_ready_subjects(
                        getattr(contexts, "defer_required_inputs", contexts.load_required_inputs)(
                            source.context
                        ),
                        days,
                        history,
                    )
                )
            ready = {day: set.intersection(*(r[day] for r in source_ready)) for day in days}
            frame["factor_history_ready"] = [
                sid in ready[day]
                for day, sid in zip(frame.decision_id, frame.security_sid, strict=True)
            ]
        output = definition.signals.output
        if isinstance(output, ScalarOutput):
            rows = []
            for day in calendar.decision_id:
                group = frame.loc[frame.decision_id == day]
                complete = len(group) > 0 and group.score.notna().all()
                value = float(group.score.mean()) if complete else float("nan")
                if output.method == "single_subject" and len(group) > 1:
                    raise ValueError("portfolio_scalar_has_multiple_subjects")
                rows.append(
                    {
                        "decision_id": day,
                        "security_sid": "portfolio",
                        "score": value,
                        "known_at": group.known_at.max() if len(group) else cutoffs[day],
                    }
                )
            frame = pd.DataFrame(rows)
        elif isinstance(output, MappedOutput):
            source_ids = {
                s.security_key: str(s.security_sid) for s in native_context.security_asset_states
            }
            pieces = []
            for mapping in output.mappings:
                piece = frame.loc[
                    frame.security_sid == source_ids[mapping.source_subject_key]
                ].copy()
                piece["security_sid"] = investment_ids[mapping.investment_security_key]
                pieces.append(piece)
            frame = pd.concat(pieces, ignore_index=True)
        if model.execution_mode == "supervised":
            readiness = frame[["decision_id", "security_sid", "factor_history_ready"]]
            result = run_aligned_supervised_model(
                investment,
                request,
                frame,
                reuse_cache=getattr(contexts, "model_cache", None),
                input_fingerprint=sha256_hexdigest(
                    {
                        "branch": branch.fingerprint,
                        "signals": [
                            (m.source_key, m.signals.materialization_id)
                            for m in materialized
                            if m.framework == branch.framework
                        ],
                        "maximum_signal_age_seconds": maximum_signal_age.total_seconds(),
                    }
                ),
            )
            trained_models[branch.framework] = result
            frame = result.scores.rename(columns={"session_date": "decision_id"}).copy()
            frame["decision_id"] = pd.to_datetime(frame.decision_id).dt.date
            frame["known_at"] = pd.to_datetime(frame.known_at, utc=True)
            frame = frame[["decision_id", "security_sid", "score", "known_at"]]
        if readiness is not None:
            frame = frame.merge(
                readiness, on=["decision_id", "security_sid"], validate="one_to_one"
            )
        scores[branch.framework] = frame
    identity = sha256_hexdigest(
        {
            **(
                {"eligibility_semantics": "usable_price_history.v1"}
                if getattr(investment.context, "unified_investment", None) is not None
                else {}
            ),
            "resolved": resolved.fingerprint,
            "signals": [
                (m.framework, m.source_key, m.signals.materialization_id) for m in materialized
            ],
            "maximum_signal_age_seconds": maximum_signal_age.total_seconds(),
        }
    )
    return PreparedFrameworkExecution(investment, scores, identity, trained_models)


def run_framework_experiment(
    selection: FrameworkExperimentSelection | FactorExperimentSelection,
    *,
    window: ResolvedRunWindow,
    resolver: FrameworkInputResolver,
    contexts: RunContextService,
    factors: FactorMaterializationService,
    signals: SignalMaterializationService,
    maximum_signal_age: timedelta,
    resolved_inputs: ResolvedFrameworkInputs | None = None,
    owned_data: CatalogFactorDataService | None = None,
    on_progress: Callable[[str, int, int], None] | None = None,
    check_cancelled: Callable[[], None] | None = None,
    prepared_execution: PreparedFrameworkExecution | None = None,
    maintenance_stop_before: date | None = None,
) -> FrameworkExperimentResult:
    prepared = prepared_execution or prepare_framework_execution(
        selection,
        window=window,
        resolver=resolver,
        contexts=contexts,
        factors=factors,
        signals=signals,
        maximum_signal_age=maximum_signal_age,
        resolved_inputs=resolved_inputs,
        owned_data=owned_data,
        on_progress=on_progress,
    )
    investment, scores, identity, trained_models = (
        prepared.investment,
        prepared.scores,
        prepared.identity,
        prepared.trained_models,
    )

    def progress(stage: str, done: int, total: int) -> None:
        if on_progress is not None:
            on_progress(stage, done, total)

    check = check_cancelled or (lambda: None)
    targets: list[FrameworkTargetResult] = []
    failures: list[FrameworkBranchFailure] = []
    costs = ("standard_10bps_per_side", "stress_20bps_per_side")
    pairs = selection.frequency_pairs()
    for ordinal, pair in enumerate(pairs):
        check()
        progress("build_strategy_targets", ordinal, len(pairs))
        try:
            targets.extend(
                build_framework_targets(
                    selection,
                    investment,
                    scores,
                    input_fingerprint=identity,
                    only_pair=pair,
                    maintenance_stop_before=maintenance_stop_before,
                    check_cancelled=check,
                )
            )
        except ExperimentCancelled:
            raise
        except Exception as error:
            failures.extend(
                FrameworkBranchFailure(
                    pair[0],
                    pair[1],
                    cost,
                    "build_strategy_targets",
                    type(error).__name__,
                    str(error),
                    datetime.now(UTC),
                )
                for cost in costs
            )
    if maintenance_stop_before is not None:
        targets = [
            replace(
                t,
                plan=replace(
                    t.plan,
                    configuration_fingerprint=sha256_hexdigest(
                        dict(
                            configuration=t.plan.configuration_fingerprint,
                            maintenance_stop_before=maintenance_stop_before,
                        )
                    ),
                    decisions=tuple(
                        d for d in t.plan.decisions if d.execution_session < maintenance_stop_before
                    ),
                ),
            )
            for t in targets
        ]
    progress("build_strategy_targets", len(pairs), len(pairs))
    backtest_items: list[InvestmentBacktestResult] = []
    total = len(pairs) * 2
    completed = 0
    for target in targets:
        for cost in costs:
            check()
            progress("simulate_backtest", completed, total)
            try:
                backtest_items.append(
                    run_investment_target_plan(
                        investment,
                        target.plan,
                        BacktestRunRequest(
                            uuid5(NAMESPACE_URL, target.plan.fingerprint + cost), cost
                        ),
                        check_cancelled=check,
                    )
                )
            except ExperimentCancelled:
                raise
            except Exception as error:
                failures.append(
                    FrameworkBranchFailure(
                        target.cross_sectional_frequency,
                        target.timing_frequency,
                        cost,
                        "simulate_backtest",
                        type(error).__name__,
                        str(error),
                        datetime.now(UTC),
                    )
                )
            completed += 1
    progress("simulate_backtest", total, total)
    evaluator = EvaluationRuntime()
    evaluations = []
    backtests = []
    by_target = {t.plan.fingerprint: t for t in targets}
    for index, backtest in enumerate(backtest_items):
        check()
        progress("evaluate_results", index, total)
        try:
            evaluated = evaluator.evaluate(investment, backtest)
        except Exception as error:
            target = by_target[backtest.target_plan.fingerprint]
            failures.append(
                FrameworkBranchFailure(
                    target.cross_sectional_frequency,
                    target.timing_frequency,
                    backtest.request.cost_profile_key,
                    "evaluate_results",
                    type(error).__name__,
                    str(error),
                    datetime.now(UTC),
                )
            )
        else:
            evaluations.append(evaluated)
            backtests.append(backtest)
    progress("evaluate_results", total, total)
    return FrameworkExperimentResult(
        identity,
        scores,
        tuple(targets),
        tuple(backtests),
        trained_models,
        tuple(evaluations),
        investment.context.run_context_id,
        tuple(failures),
    )
