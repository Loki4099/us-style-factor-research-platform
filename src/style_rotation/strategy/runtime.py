"""The sole v0.24 research Strategy target-construction boundary."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from time import perf_counter
from typing import Literal

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from style_rotation.catalog.research_contract_types import StrategyParameterPresetSeed
from style_rotation.catalog.research_methods import (
    ResearchStrategySeed,
    current_research_method_registry,
    required_strategy_population,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.execution_constraints import (
    ExecutionConstraintIndex,
    ExecutionConstraintInvariantError,
    build_execution_constraint_index,
    has_frozen_evidence,
    is_tradable,
)
from style_rotation.experiment.run_context import ResolvedRunContext
from style_rotation.experiment.schedule import DecisionSchedule
from style_rotation.model.runtime import ModelRunRequest, ModelRuntimeResult

ResearchMode = Literal["formal", "exploratory"]
DefenseVariantKey = Literal["none", "rsp_spy63_relative_strength_defense"]


class StrategyRuntimeError(ValueError):
    """A Strategy target cannot satisfy its exact v0.24 inputs and definition."""


@dataclass(frozen=True, slots=True)
class StrategyRunRequest:
    cell_request_id: uuid.UUID
    strategy_member_id: str
    model_member_id: str
    variant_key: str
    preset_key: str
    research_mode: ResearchMode
    defense_variant_key: DefenseVariantKey = "none"

    def __post_init__(self) -> None:
        if not self.strategy_member_id.strip() or not self.model_member_id.strip():
            raise StrategyRuntimeError("strategy_request_identity_is_blank")
        if not self.variant_key.strip() or not self.preset_key.strip():
            raise StrategyRuntimeError("strategy_request_definition_is_blank")
        if self.defense_variant_key not in {
            "none",
            "rsp_spy63_relative_strength_defense",
        }:
            raise StrategyRuntimeError("strategy_defense_variant_is_unknown")


@dataclass(frozen=True, slots=True)
class StrategyRankedCandidate:
    security_sid: uuid.UUID
    score: float
    rank: int
    priority: int
    retained_by_buffer: bool


@dataclass(frozen=True, slots=True)
class StrategyTargetPosition:
    security_sid: uuid.UUID
    score: float
    rank: int
    slot_share: float
    target_weight: float
    retained_by_buffer: bool


@dataclass(frozen=True, slots=True)
class StrategyTargetDecision:
    decision_session: date
    execution_session: date
    eligible_count: int
    rankable_count: int
    coverage_ratio: float
    target_k: int
    candidates: tuple[StrategyRankedCandidate, ...]
    positions: tuple[StrategyTargetPosition, ...]
    reserve_target_weight: float


@dataclass(frozen=True, slots=True)
class StrategyExecutionStats:
    decision_count: int
    target_row_count: int
    score_slice_reused: bool
    score_validation_seconds: float
    decision_build_seconds: float
    target_frame_seconds: float


@dataclass(frozen=True, slots=True)
class StrategyRuntimeResult:
    strategy_id: str
    run_context_id: str
    target_dataset_id: uuid.UUID
    target_fingerprint: str
    source_score_dataset_id: uuid.UUID
    source_score_fingerprint: str
    signal_materialization_id: str
    source_training_context_id: uuid.UUID
    source_model_request: ModelRunRequest
    schedule: DecisionSchedule
    request: StrategyRunRequest
    decisions: tuple[StrategyTargetDecision, ...]
    targets: pd.DataFrame
    stats: StrategyExecutionStats
    reused: bool = False


class StrategyRuntime:
    """Sample daily scores and build targets; never launch or orchestrate experiments."""

    def __init__(self) -> None:
        self._cache: dict[str, StrategyRuntimeResult] = {}
        self._score_session_axes: dict[str, pd.Series] = {}
        self._scheduled_scores: dict[str, pd.DataFrame] = {}
        self._scores_by_decision_session: dict[str, dict[date, pd.DataFrame]] = {}
        self._eligible_by_decision_session: dict[str, dict[date, frozenset[uuid.UUID]]] = {}
        self._target_run_contexts: dict[str, str] = {}
        self._score_run_contexts: dict[str, str] = {}
        self._slice_run_contexts: dict[str, str] = {}
        self._eligibility_run_contexts: dict[str, str] = {}

    def build_targets(
        self,
        context: ResolvedRunContext,
        model: ModelRuntimeResult,
        schedule: DecisionSchedule,
        request: StrategyRunRequest,
    ) -> StrategyRuntimeResult:
        validation_started = perf_counter()
        definition, preset = _resolve_strategy(request, schedule=schedule)
        _require_defense_scope(context, request.defense_variant_key)
        if not set(context.instrument_families).intersection(
            definition.applicable_instrument_families
        ):
            raise StrategyRuntimeError(
                f"strategy_does_not_support_instrument_families:{context.instrument_families}"
            )
        if request.model_member_id != model.training_context.model_member_id:
            raise StrategyRuntimeError("strategy_model_member_differs_from_score_dataset")
        if model.score_dataset_id != _single_score_dataset_id(model.scores):
            raise StrategyRuntimeError("strategy_score_dataset_identity_differs_from_rows")
        if "session_date" not in model.scores.columns:
            raise StrategyRuntimeError("strategy_score_schema_is_incomplete")
        identity = _target_identity(
            context=context,
            request=request,
            definition=definition,
            preset=preset,
            source_score_dataset_id=model.score_dataset_id,
            source_score_fingerprint=model.score_fingerprint,
            schedule=schedule,
        )
        fingerprint = sha256_hexdigest(identity)
        cached = self._cache.get(fingerprint)
        if cached is not None:
            return replace(cached, reused=True, targets=cached.targets.copy(deep=True))

        score_slice_key = sha256_hexdigest(
            {
                "score_fingerprint": model.score_fingerprint,
                "schedule_fingerprint": schedule.schedule_fingerprint,
                "run_context_id": context.run_context_id,
            }
        )
        scores = self._scheduled_scores.get(score_slice_key)
        score_slice_reused = scores is not None
        if scores is None:
            session_axis = self._score_session_axes.get(model.score_fingerprint)
            if session_axis is None:
                session_axis = pd.to_datetime(
                    model.scores["session_date"],
                    errors="raise",
                )
                self._score_session_axes[model.score_fingerprint] = session_axis
                self._score_run_contexts[model.score_fingerprint] = context.run_context_id
            scores = _validated_scores(
                model.scores,
                context=context,
                schedule=schedule,
                session_axis=session_axis,
            )
            self._scheduled_scores[score_slice_key] = scores
            self._slice_run_contexts[score_slice_key] = context.run_context_id
        scores_by_session = self._scores_by_decision_session.get(score_slice_key)
        if scores_by_session is None:
            scores_by_session = {
                session: frame for session, frame in scores.groupby("session_date", sort=False)
            }
            self._scores_by_decision_session[score_slice_key] = scores_by_session
        eligibility_key = sha256_hexdigest(
            {
                "run_context_id": context.run_context_id,
                "schedule_fingerprint": schedule.schedule_fingerprint,
                "variant_key": request.variant_key,
            }
        )
        eligible_by_session = self._eligible_by_decision_session.get(eligibility_key)
        if eligible_by_session is None:
            eligible_by_session = _eligible_for_schedule(
                context,
                schedule,
                applicable_instrument_families=frozenset(definition.applicable_instrument_families),
            )
            self._eligible_by_decision_session[eligibility_key] = eligible_by_session
            self._eligibility_run_contexts[eligibility_key] = context.run_context_id
        score_validation_seconds = perf_counter() - validation_started
        execution_index = build_execution_constraint_index(context)
        actual_holding_sids: set[str] = set()
        last_execution_session: date | None = None
        decisions: list[StrategyTargetDecision] = []
        columns: dict[str, list[object]] = {
            "strategy_target_id": [],
            "strategy_id": [],
            "decision_schedule_id": [],
            "decision_session": [],
            "security_sid": [],
            "source_score_dataset_id": [],
            "score": [],
            "rank": [],
            "candidate_priority": [],
            "selected_at_decision": [],
            "slot_share": [],
            "target_weight": [],
            "retained_by_buffer": [],
            "known_at": [],
            "execution_session": [],
        }
        target_k_value = preset.parameters["target_k"]
        if isinstance(target_k_value, bool) or not isinstance(target_k_value, int):
            raise StrategyRuntimeError("strategy_target_k_is_not_an_integer")
        target_k = target_k_value
        selection_buffer = str(preset.parameters["selection_buffer"])
        strategy_id = f"{definition.variant_key}:{preset.preset_key}:v{definition.version_number}"
        target_dataset_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"migratorybird:v0.24:strategy-target:{fingerprint}",
        )
        target_id_text = str(target_dataset_id)
        score_id_text = str(model.score_dataset_id)
        schedule_id_text = str(schedule.schedule_id)
        security_by_text = {
            str(item.security_sid): item.security_sid for item in context.security_asset_states
        }
        security_text = {value: key for key, value in security_by_text.items()}
        decision_build_started = perf_counter()
        for point in schedule.decisions:
            actual_holding_sids = _apply_holding_identity_settlements(
                actual_holding_sids,
                index=execution_index,
                after=last_execution_session,
                through=point.decision_session,
                settlement_currency=context.currencies[0],
            )
            actual_previous = frozenset(
                security_by_text[value]
                for value in actual_holding_sids
                if value in security_by_text
            )
            eligible = eligible_by_session[point.decision_session]
            try:
                session_scores = scores_by_session[point.decision_session]
            except KeyError as error:
                raise StrategyRuntimeError("strategy_score_lacks_a_decision_session") from error
            eligible_text = {security_text[value] for value in eligible}
            score_security = session_scores["security_sid"].to_numpy(dtype=str)
            eligible_mask = np.fromiter(
                (value in eligible_text for value in score_security),
                dtype=np.bool_,
                count=len(score_security),
            )
            decision_scores = session_scores.iloc[np.flatnonzero(eligible_mask)]
            if len(decision_scores) != len(eligible):
                raise StrategyRuntimeError("strategy_score_rows_do_not_cover_eligible_population")
            decision_scores, eligible = _ranking_population(
                decision_scores,
                eligible=eligible,
                asset_selection_mode=context.asset_selection_mode,
                security_text=security_text,
            )
            if bool((decision_scores["known_at"] > point.cutoff_at).any()):
                raise StrategyRuntimeError("strategy_score_is_known_after_decision_cutoff")
            decision = _build_decision(
                decision_scores,
                eligible=eligible,
                previous=actual_previous,
                definition=definition,
                target_k=target_k,
                research_mode=request.research_mode,
                selection_buffer=selection_buffer,
                decision_session=point.decision_session,
                execution_session=point.execution_session,
                security_by_text=security_by_text,
            )
            decisions.append(decision)
            actual_holding_sids = _project_executed_holding_identities(
                decision,
                current=actual_holding_sids,
                execution_session=point.execution_session,
                index=execution_index,
            )
            actual_holding_sids = _apply_holding_identity_settlements(
                actual_holding_sids,
                index=execution_index,
                after=point.decision_session,
                through=point.execution_session,
                settlement_currency=context.currencies[0],
            )
            last_execution_session = point.execution_session
            selected = {item.security_sid: item for item in decision.positions}
            candidate_count = len(decision.candidates)
            positions = tuple(selected.get(item.security_sid) for item in decision.candidates)
            columns["strategy_target_id"].extend([target_id_text] * candidate_count)
            columns["strategy_id"].extend([strategy_id] * candidate_count)
            columns["decision_schedule_id"].extend([schedule_id_text] * candidate_count)
            columns["decision_session"].extend([point.decision_session] * candidate_count)
            columns["security_sid"].extend(
                security_text[item.security_sid] for item in decision.candidates
            )
            columns["source_score_dataset_id"].extend([score_id_text] * candidate_count)
            columns["score"].extend(item.score for item in decision.candidates)
            columns["rank"].extend(item.rank for item in decision.candidates)
            columns["candidate_priority"].extend(item.priority for item in decision.candidates)
            columns["selected_at_decision"].extend(item is not None for item in positions)
            columns["slot_share"].extend(
                0.0 if item is None else item.slot_share for item in positions
            )
            columns["target_weight"].extend(
                0.0 if item is None else item.target_weight for item in positions
            )
            columns["retained_by_buffer"].extend(
                item.retained_by_buffer for item in decision.candidates
            )
            columns["known_at"].extend([point.cutoff_at] * candidate_count)
            columns["execution_session"].extend([point.execution_session] * candidate_count)
        decision_build_seconds = perf_counter() - decision_build_started
        target_frame_started = perf_counter()
        frame = pd.DataFrame(columns)
        _validate_target_frame(frame, expected_decisions=len(schedule.decisions))
        target_frame_seconds = perf_counter() - target_frame_started
        result = StrategyRuntimeResult(
            strategy_id=strategy_id,
            run_context_id=context.run_context_id,
            target_dataset_id=target_dataset_id,
            target_fingerprint=fingerprint,
            source_score_dataset_id=model.score_dataset_id,
            source_score_fingerprint=model.score_fingerprint,
            signal_materialization_id=model.signal_materialization_id,
            source_training_context_id=model.training_context.training_context_id,
            source_model_request=model.request,
            schedule=schedule,
            request=request,
            decisions=tuple(decisions),
            targets=frame,
            stats=StrategyExecutionStats(
                decision_count=len(decisions),
                target_row_count=len(frame),
                score_slice_reused=score_slice_reused,
                score_validation_seconds=score_validation_seconds,
                decision_build_seconds=decision_build_seconds,
                target_frame_seconds=target_frame_seconds,
            ),
        )
        self._cache[fingerprint] = result
        self._target_run_contexts[fingerprint] = context.run_context_id
        return replace(result, targets=result.targets.copy(deep=True))

    def rebind_cell(
        self,
        result: StrategyRuntimeResult,
        *,
        cell_request_id: uuid.UUID,
    ) -> StrategyRuntimeResult:
        """Bind a cost branch without changing the cost-neutral Strategy Target."""

        request = replace(result.request, cell_request_id=cell_request_id)
        _resolve_strategy(request, schedule=result.schedule)
        return replace(
            result,
            request=request,
            reused=True,
            targets=result.targets.copy(deep=True),
        )

    def evict_run_context(self, run_context_id: str) -> bool:
        """Release target, score-axis, and schedule-slice state for one experiment."""

        target_keys = tuple(
            key for key, owner in self._target_run_contexts.items() if owner == run_context_id
        )
        score_keys = tuple(
            key for key, owner in self._score_run_contexts.items() if owner == run_context_id
        )
        slice_keys = tuple(
            key for key, owner in self._slice_run_contexts.items() if owner == run_context_id
        )
        eligibility_keys = tuple(
            key for key, owner in self._eligibility_run_contexts.items() if owner == run_context_id
        )
        for key in target_keys:
            self._cache.pop(key, None)
            self._target_run_contexts.pop(key, None)
        for key in score_keys:
            self._score_session_axes.pop(key, None)
            self._score_run_contexts.pop(key, None)
        for key in slice_keys:
            self._scheduled_scores.pop(key, None)
            self._scores_by_decision_session.pop(key, None)
            self._slice_run_contexts.pop(key, None)
        for key in eligibility_keys:
            self._eligible_by_decision_session.pop(key, None)
            self._eligibility_run_contexts.pop(key, None)
        return bool(target_keys or score_keys or slice_keys or eligibility_keys)


def _resolve_strategy(
    request: StrategyRunRequest,
    *,
    schedule: DecisionSchedule,
) -> tuple[ResearchStrategySeed, StrategyParameterPresetSeed]:
    registry = current_research_method_registry()
    definitions = tuple(
        item for item in registry.strategies if item.variant_key == request.variant_key
    )
    presets = tuple(
        item
        for item in registry.strategy_presets
        if item.strategy_variant_key == request.variant_key
        and item.preset_key == request.preset_key
    )
    if len(definitions) != 1 or len(presets) != 1:
        raise StrategyRuntimeError("strategy_definition_or_preset_is_not_unique")
    definition, preset = definitions[0], presets[0]
    if schedule.schedule_key not in definition.decision_schedule_keys:
        raise StrategyRuntimeError("strategy_does_not_support_decision_schedule")
    if request.defense_variant_key != "none":
        defenses = {item.variant_key for item in registry.defenses}
        if request.defense_variant_key not in defenses:
            raise StrategyRuntimeError("strategy_defense_variant_is_unknown")
    return definition, preset


def _require_defense_scope(
    context: ResolvedRunContext,
    defense_variant_key: DefenseVariantKey,
) -> None:
    if defense_variant_key == "none":
        return
    registry = current_research_method_registry()
    defense = registry.defense(defense_variant_key)
    supported = (
        set(context.market_keys).issubset(defense.applicable_market_keys)
        and set(context.instrument_families).issubset(defense.applicable_instrument_families)
        and context.universe_key in defense.required_universe_keys
    )
    if not supported:
        raise StrategyRuntimeError(
            "strategy_defense_does_not_support_run_context:"
            f"{defense_variant_key}:{context.market_execution_environment_key}"
        )


def _target_identity(
    *,
    context: ResolvedRunContext,
    request: StrategyRunRequest,
    definition: ResearchStrategySeed,
    preset: StrategyParameterPresetSeed,
    source_score_dataset_id: uuid.UUID,
    source_score_fingerprint: str,
    schedule: DecisionSchedule,
) -> dict[str, object]:
    identity = {
        "contract_release_sha256": context.contract_release_sha256,
        "market_execution_environment_key": context.market_execution_environment_key,
        "asset_pool_revision_id": context.asset_pool_revision_id,
        "source_score_dataset_id": source_score_dataset_id,
        "strategy_definition_and_preset": {
            "strategy_member_id": request.strategy_member_id,
            "model_member_id": request.model_member_id,
            "variant_key": definition.variant_key,
            "variant_version": definition.version_number,
            "preset_key": preset.preset_key,
            "preset_version": preset.version_number,
            "parameters": preset.parameters,
            "research_mode": request.research_mode,
            "defense_variant_key": request.defense_variant_key,
            "source_score_fingerprint": source_score_fingerprint,
        },
        "decision_schedule_id": schedule.schedule_id,
        "resolved_window": context.window.identity_document(),
        "execution_market_data_binding_id": context.binding("valuation_market").dataset_revision_id,
        "lifecycle_evidence_fingerprints": tuple(
            item.evidence_fingerprint for item in context.lifecycle_events
        ),
    }
    policy = current_research_method_registry().runtime_identity_policy
    if set(identity) != set(policy.strategy_target_identity_fields):
        raise StrategyRuntimeError("strategy_target_identity_fields_differ_from_contract")
    if set(identity) & set(policy.strategy_target_forbidden_fields):
        raise StrategyRuntimeError("strategy_target_identity_contains_forbidden_field")
    return identity


def _single_score_dataset_id(scores: pd.DataFrame) -> uuid.UUID:
    if "score_dataset_id" not in scores.columns:
        raise StrategyRuntimeError("strategy_score_dataset_column_is_absent")
    values = tuple(scores["score_dataset_id"].astype(str).drop_duplicates())
    if len(values) != 1:
        raise StrategyRuntimeError("strategy_score_dataset_column_is_not_unique")
    return uuid.UUID(values[0])


def _validated_scores(
    scores: pd.DataFrame,
    *,
    context: ResolvedRunContext,
    schedule: DecisionSchedule,
    session_axis: pd.Series,
) -> pd.DataFrame:
    required = {
        "model_member_id",
        "security_sid",
        "session_date",
        "score",
        "missing_reason",
        "known_at",
    }
    if not required.issubset(scores.columns):
        raise StrategyRuntimeError("strategy_score_schema_is_incomplete")
    requested_sessions = {item.decision_session for item in schedule.decisions}
    requested_timestamps = pd.to_datetime(tuple(sorted(requested_sessions)))
    frame = scores.loc[session_axis.isin(requested_timestamps)].copy()
    frame["security_sid"] = frame["security_sid"].astype(str)
    frame["session_date"] = session_axis.loc[frame.index].dt.date
    frame["known_at"] = pd.to_datetime(frame["known_at"], errors="raise", utc=True)
    if frame.duplicated(["model_member_id", "security_sid", "session_date"]).any():
        raise StrategyRuntimeError("strategy_score_primary_key_is_duplicated")
    if not requested_sessions.issubset(set(frame["session_date"])):
        raise StrategyRuntimeError("strategy_score_lacks_a_decision_session")
    known_sids = {str(value) for value in context.available_security_sids}
    if not set(frame["security_sid"]).issubset(known_sids):
        raise StrategyRuntimeError("strategy_score_escaped_run_population")
    return frame


def _eligible_for_schedule(
    context: ResolvedRunContext,
    schedule: DecisionSchedule,
    *,
    applicable_instrument_families: frozenset[str],
) -> dict[date, frozenset[uuid.UUID]]:
    """Project interval eligibility once over an immutable Decision Schedule."""

    decision_dates = tuple(item.decision_session for item in schedule.decisions)
    if getattr(context, "unified_investment", None) is not None:
        from style_rotation.experiment.unified_eligibility import eligible_investment_sessions

        admitted = eligible_investment_sessions(context.unified_investment, sessions=decision_dates)
        families = {
            i.security_sid
            for i in context.security_asset_states
            if i.instrument_family in applicable_instrument_families
        }
        result = {
            day: frozenset(sid for sid, days in admitted.items() if sid in families and day in days)
            for day in decision_dates
        }
        if any(not values for values in result.values()):
            raise StrategyRuntimeError("strategy_has_no_eligible_security_on_decision")
        return result
    decision_axis = np.asarray(decision_dates, dtype="datetime64[D]")
    projected = [set[uuid.UUID]() for _ in decision_dates]
    for item in context.security_asset_states:
        if (
            not item.population_available
            or not item.is_tradable
            or item.instrument_family not in applicable_instrument_families
        ):
            continue
        start = (
            0
            if item.effective_from is None
            else int(
                np.searchsorted(decision_axis, np.datetime64(item.effective_from, "D"), side="left")
            )
        )
        stop = (
            len(decision_dates)
            if item.effective_to is None
            else int(
                np.searchsorted(decision_axis, np.datetime64(item.effective_to, "D"), side="left")
            )
        )
        for ordinal in range(start, stop):
            projected[ordinal].add(item.security_sid)
    result: dict[date, frozenset[uuid.UUID]] = {}
    for session, eligible in zip(decision_dates, projected, strict=True):
        if not eligible:
            raise StrategyRuntimeError("strategy_has_no_eligible_security_on_decision")
        result[session] = frozenset(eligible)
    return result


def _project_executed_holding_identities(
    decision: StrategyTargetDecision,
    *,
    current: set[str],
    execution_session: date,
    index: ExecutionConstraintIndex,
) -> set[str]:
    frozen = {
        security_sid
        for security_sid in current
        if not _strategy_is_tradable(index, security_sid, execution_session)
    }
    for security_sid in frozen:
        _strategy_require_frozen_evidence(index, security_sid, execution_session)

    def available(security_sid: str) -> bool:
        tradable = _strategy_is_tradable(index, security_sid, execution_session)
        if not tradable:
            _strategy_require_frozen_evidence(index, security_sid, execution_session)
        return tradable

    shares, _skipped, _shortfall = _candidate_execution_slot_shares(
        decision,
        frozen_sids=frozen,
        # Availability decides whether an intended order filled; it must not
        # promote a lower-ranked Security into the frozen Strategy target.
        available=lambda _security_sid: True,
    )
    return frozen | {security_sid for security_sid in shares if available(security_sid)}


def _candidate_execution_slot_shares(
    decision: StrategyTargetDecision,
    *,
    frozen_sids: set[str],
    available: Callable[[str], bool],
) -> tuple[dict[str, float], int, int]:
    """Walk one frozen priority and preserve fractional boundary-tie slots."""

    remaining = float(max(0, decision.target_k - len(frozen_sids)))
    selected: dict[str, float] = {}
    skipped = 0
    start = 0
    candidates = decision.candidates
    while remaining > 0 and start < len(candidates):
        first = candidates[start]
        stop = start + 1
        while (
            stop < len(candidates)
            and candidates[stop].retained_by_buffer == first.retained_by_buffer
            and candidates[stop].score == first.score
        ):
            stop += 1
        group: list[str] = []
        for candidate in candidates[start:stop]:
            security_sid = str(candidate.security_sid)
            if security_sid in frozen_sids:
                continue
            if not available(security_sid):
                skipped += 1
                continue
            group.append(security_sid)
        if group:
            slots = min(remaining, float(len(group)))
            share = slots / float(len(group))
            selected.update({security_sid: share for security_sid in group})
            remaining -= slots
        start = stop
    if abs(remaining - round(remaining)) > 1e-12:
        raise StrategyRuntimeError("strategy_execution_slot_shortfall_is_fractional")
    return selected, skipped, int(round(remaining))


def _strategy_is_tradable(
    index: ExecutionConstraintIndex,
    security_sid: str,
    session: date,
) -> bool:
    try:
        return is_tradable(index, security_sid, session)
    except ExecutionConstraintInvariantError as error:
        raise StrategyRuntimeError(f"strategy_{error}") from error


def _strategy_require_frozen_evidence(
    index: ExecutionConstraintIndex,
    security_sid: str,
    session: date,
) -> None:
    if not has_frozen_evidence(index, security_sid, session):
        raise StrategyRuntimeError(
            f"strategy_untradeability_lacks_evidence:{security_sid}:{session}"
        )


def _apply_holding_identity_settlements(
    holdings: set[str],
    *,
    index: ExecutionConstraintIndex,
    after: date | None,
    through: date,
    settlement_currency: str,
) -> set[str]:
    result = set(holdings)
    for session in sorted(index.settlements_by_session):
        if (after is not None and session <= after) or session > through:
            continue
        events = index.settlements_by_session[session]
        sources = tuple(str(item.security_sid) for item in events)
        if len(sources) != len(set(sources)):
            raise StrategyRuntimeError("strategy_lifecycle_settlement_source_is_duplicated")
        for event in events:
            source_sid = str(event.security_sid)
            if source_sid not in result:
                continue
            document = event.settlement_document
            if not isinstance(document, dict):
                raise StrategyRuntimeError("strategy_lifecycle_settlement_is_incomplete")
            legs = document.get("settlement_legs")
            if not isinstance(legs, list) or not legs:
                raise StrategyRuntimeError("strategy_lifecycle_settlement_legs_are_incomplete")
            declared_count = document.get("settlement_leg_count")
            if declared_count is not None and declared_count != len(legs):
                raise StrategyRuntimeError("strategy_lifecycle_settlement_leg_count_differs")
            successors: set[str] = set()
            for leg in legs:
                if not isinstance(leg, dict):
                    raise StrategyRuntimeError("strategy_lifecycle_settlement_leg_is_invalid")
                kind = leg.get("leg_kind")
                if kind == "cash":
                    try:
                        amount = float(str(leg.get("cash_amount_per_source_share")))
                    except (TypeError, ValueError) as error:
                        raise StrategyRuntimeError(
                            "strategy_lifecycle_cash_amount_is_invalid"
                        ) from error
                    if (
                        leg.get("valuation_policy") != "fixed_cash"
                        or leg.get("currency") != settlement_currency
                        or leg.get("target_security_id") is not None
                        or leg.get("quantity_per_source_share") is not None
                        or not np.isfinite(amount)
                        or amount <= 0
                    ):
                        raise StrategyRuntimeError("strategy_lifecycle_cash_leg_is_invalid")
                    continue
                if kind != "successor_security":
                    raise StrategyRuntimeError("strategy_lifecycle_settlement_leg_kind_is_unknown")
                target = leg.get("target_security_id")
                try:
                    quantity = float(str(leg.get("quantity_per_source_share")))
                except (TypeError, ValueError) as error:
                    raise StrategyRuntimeError(
                        "strategy_lifecycle_successor_quantity_is_invalid"
                    ) from error
                if (
                    leg.get("valuation_policy") != "successor_market_value"
                    or target is None
                    or leg.get("cash_amount_per_source_share") is not None
                    or not np.isfinite(quantity)
                    or quantity <= 0
                ):
                    raise StrategyRuntimeError("strategy_lifecycle_successor_leg_is_invalid")
                successors.add(str(target))
            result.remove(source_sid)
            result.update(successors)
    return result


def _build_decision(
    scores: pd.DataFrame,
    *,
    eligible: frozenset[uuid.UUID],
    previous: frozenset[uuid.UUID],
    definition: ResearchStrategySeed,
    target_k: int,
    research_mode: ResearchMode,
    selection_buffer: str,
    decision_session: date,
    execution_session: date,
    security_by_text: Mapping[str, uuid.UUID],
) -> StrategyTargetDecision:
    values = pd.to_numeric(scores["score"], errors="coerce").to_numpy(dtype=np.float64)
    missing = scores["missing_reason"].notna().to_numpy()
    rankable_mask = np.isfinite(values) & ~missing
    eligible_count = len(eligible)
    rankable_values = values[rankable_mask]
    rankable_sids = scores["security_sid"].to_numpy(dtype=str)[rankable_mask]
    rankable_count = len(rankable_values)
    coverage = rankable_count / eligible_count
    minimum = required_strategy_population(
        definition,
        target_k=target_k,
        formal=research_mode == "formal",
    )
    if eligible_count < minimum:
        raise StrategyRuntimeError(
            "strategy_eligible_count_below_minimum:"
            f"decision_session={decision_session.isoformat()}:"
            f"eligible_count={eligible_count}:minimum={minimum}"
        )
    if research_mode == "formal" and rankable_count < minimum:
        raise StrategyRuntimeError(
            "strategy_rankable_count_below_formal_minimum:"
            f"decision_session={decision_session.isoformat()}:"
            f"rankable_count={rankable_count}:minimum={minimum}"
        )
    coverage_floor = (
        definition.execution_policy.formal_population.minimum_rankable_fraction_of_eligible
        if research_mode == "formal"
        else 0.9
    )
    if coverage < coverage_floor:
        raise StrategyRuntimeError(
            "strategy_rankable_coverage_below_policy_minimum:"
            f"decision_session={decision_session.isoformat()}:"
            f"coverage={coverage}:minimum={coverage_floor}"
        )
    if rankable_count < target_k:
        raise StrategyRuntimeError("strategy_rankable_count_below_k")
    if (
        research_mode == "formal"
        and target_k
        > rankable_count
        * definition.execution_policy.formal_population.maximum_target_fraction_of_rankable
    ):
        raise StrategyRuntimeError("strategy_target_exceeds_rankable_population_limit")

    candidates, positions = select_ranked_targets(
        rankable_sids=rankable_sids,
        rankable_values=rankable_values,
        previous=previous,
        target_k=target_k,
        buffer_rank=target_k + target_k // 2 if selection_buffer == "half_k" else None,
        security_by_text=security_by_text,
    )
    return StrategyTargetDecision(
        decision_session=decision_session,
        execution_session=execution_session,
        eligible_count=eligible_count,
        rankable_count=rankable_count,
        coverage_ratio=coverage,
        target_k=target_k,
        candidates=candidates,
        positions=positions,
        reserve_target_weight=0.0,
    )


def select_ranked_targets(
    *,
    rankable_sids: NDArray[np.str_],
    rankable_values: NDArray[np.float64],
    previous: frozenset[uuid.UUID],
    target_k: int,
    buffer_rank: int | None,
    security_by_text: Mapping[str, uuid.UUID],
) -> tuple[tuple[StrategyRankedCandidate, ...], tuple[StrategyTargetPosition, ...]]:
    """Select from a caller-validated population using the legacy buffer/tie rule.

    Population eligibility, score availability and executed holding identities
    remain the caller's responsibility. No execution or timing state is inferred.
    """
    rankable_count = len(rankable_values)
    if target_k < 1 or rankable_count < target_k:
        raise StrategyRuntimeError("strategy_rankable_count_below_k")
    if len(rankable_sids) != rankable_count:
        raise StrategyRuntimeError("strategy_score_population_length_mismatch")
    # Canonical score-descending / Security-ascending order. NumPy arrays avoid
    # constructing one Pandas Series for every candidate in every decision.
    score_order = np.lexsort((rankable_sids, -rankable_values))
    ordered_sids = rankable_sids[score_order]
    ordered_scores = rankable_values[score_order]
    ordinal_ranks = np.arange(1, rankable_count + 1, dtype=np.int64)
    group_starts = np.empty(rankable_count, dtype=np.bool_)
    group_starts[0] = True
    group_starts[1:] = ordered_scores[1:] != ordered_scores[:-1]
    ranks = np.maximum.accumulate(np.where(group_starts, ordinal_ranks, 0))
    previous_text = {str(value) for value in previous}
    if buffer_rank is not None and buffer_rank < target_k:
        raise StrategyRuntimeError("holding_buffer_rank_must_be_at_least_top_k")
    buffer_limit = buffer_rank if buffer_rank is not None else target_k
    retained = (
        np.fromiter(
            (security_sid in previous_text for security_sid in ordered_sids),
            dtype=np.bool_,
            count=rankable_count,
        )
        & (ranks <= buffer_limit)
        & (buffer_rank is not None)
    )
    priority_order = np.concatenate((np.flatnonzero(retained), np.flatnonzero(~retained)))
    priority_sids = ordered_sids[priority_order]
    priority_scores = ordered_scores[priority_order]
    priority_ranks = ranks[priority_order]
    priority_retained = retained[priority_order]
    try:
        priority_security_ids = tuple(
            security_by_text[str(security_sid)] for security_sid in priority_sids
        )
    except KeyError as error:
        raise StrategyRuntimeError("strategy_score_security_is_not_in_run_context") from error
    candidates = tuple(
        StrategyRankedCandidate(
            security_sid=security_sid,
            score=float(score),
            rank=int(rank),
            priority=ordinal,
            retained_by_buffer=bool(is_retained),
        )
        for ordinal, (security_sid, score, rank, is_retained) in enumerate(
            zip(
                priority_security_ids,
                priority_scores,
                priority_ranks,
                priority_retained,
                strict=True,
            ),
            start=1,
        )
    )
    slot_shares = np.zeros(rankable_count, dtype=np.float64)
    remaining = float(target_k)
    start = 0
    while remaining > 0 and start < rankable_count:
        stop = start + 1
        while (
            stop < rankable_count
            and priority_retained[stop] == priority_retained[start]
            and priority_scores[stop] == priority_scores[start]
        ):
            stop += 1
        group_count = stop - start
        slots = min(remaining, float(group_count))
        share = slots / float(group_count)
        slot_shares[start:stop] = share
        remaining -= slots
        start = stop
    if abs(remaining) > 1e-12:
        raise StrategyRuntimeError("strategy_target_slots_are_not_filled")
    selected = np.flatnonzero(slot_shares > 0)
    positions = tuple(
        sorted(
            (
                StrategyTargetPosition(
                    security_sid=priority_security_ids[index],
                    score=float(priority_scores[index]),
                    rank=int(priority_ranks[index]),
                    slot_share=float(slot_shares[index]),
                    target_weight=float(slot_shares[index] / float(target_k)),
                    retained_by_buffer=bool(priority_retained[index]),
                )
                for index in selected
            ),
            key=lambda item: str(item.security_sid),
        )
    )
    total = sum(item.target_weight for item in positions)
    if not positions or not np.isclose(total, 1.0, rtol=0.0, atol=1e-12):
        raise StrategyRuntimeError("strategy_target_weights_do_not_sum_to_one")
    return candidates, positions


def _ranking_population(
    scores: pd.DataFrame,
    *,
    eligible: frozenset[uuid.UUID],
    asset_selection_mode: str,
    security_text: Mapping[uuid.UUID, str],
) -> tuple[pd.DataFrame, frozenset[uuid.UUID]]:
    """Keep newly admitted dynamic members pending until Factor warm-up completes."""

    if asset_selection_mode != "all_pool":
        return scores, eligible
    pending = scores["missing_reason"].astype("string").eq("insufficient_history").fillna(False)
    if not bool(pending.any()):
        return scores, eligible
    pending_sids = frozenset(scores.loc[pending, "security_sid"].astype(str))
    ready_eligible = frozenset(
        security_sid for security_sid in eligible if security_text[security_sid] not in pending_sids
    )
    return scores.loc[~pending].copy(), ready_eligible


def _validate_target_frame(frame: pd.DataFrame, *, expected_decisions: int) -> None:
    if frame.empty:
        raise StrategyRuntimeError("strategy_target_dataset_is_empty")
    key = ["strategy_target_id", "decision_session", "security_sid"]
    if frame.duplicated(key).any():
        raise StrategyRuntimeError("strategy_target_primary_key_is_duplicated")
    if frame["decision_session"].nunique() != expected_decisions:
        raise StrategyRuntimeError("strategy_target_does_not_cover_every_decision")
    totals = frame.groupby("decision_session", sort=True)["target_weight"].sum()
    if not bool(np.isclose(totals.to_numpy(), 1.0, rtol=0.0, atol=1e-12).all()):
        raise StrategyRuntimeError("strategy_target_daily_weights_do_not_sum_to_one")


__all__ = [
    "ResearchMode",
    "DefenseVariantKey",
    "StrategyRunRequest",
    "StrategyExecutionStats",
    "StrategyRuntime",
    "StrategyRuntimeError",
    "StrategyRuntimeResult",
    "StrategyRankedCandidate",
    "StrategyTargetDecision",
    "StrategyTargetPosition",
]
