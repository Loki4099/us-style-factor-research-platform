"""The sole v0.24 research Strategy target-construction boundary."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import date
from typing import Literal

import numpy as np
import pandas as pd

from style_rotation.catalog.research_contract_types import StrategyParameterPresetSeed
from style_rotation.catalog.research_methods import (
    ResearchStrategySeed,
    current_research_method_registry,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.run_context import ResolvedRunContext, RunSecurityEligibility
from style_rotation.experiment.schedule import DecisionSchedule
from style_rotation.model.runtime import ModelRunRequest, ModelRuntimeResult

ResearchMode = Literal["formal", "exploratory"]
DefenseVariantKey = Literal["none", "rsp_spy63_relative_strength_defense"]


class StrategyRuntimeError(ValueError):
    """A Strategy target cannot satisfy its exact v0.24 inputs and definition."""


@dataclass(frozen=True, slots=True)
class StrategyRunRequest:
    experiment_run_id: uuid.UUID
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
    reused: bool = False


class StrategyRuntime:
    """Sample daily scores and build targets; never launch or orchestrate experiments."""

    def __init__(self) -> None:
        self._cache: dict[str, StrategyRuntimeResult] = {}
        self._score_session_axes: dict[str, pd.Series] = {}
        self._scheduled_scores: dict[str, pd.DataFrame] = {}
        self._scores_by_decision_session: dict[str, dict[date, pd.DataFrame]] = {}

    def build_targets(
        self,
        context: ResolvedRunContext,
        model: ModelRuntimeResult,
        schedule: DecisionSchedule,
        request: StrategyRunRequest,
    ) -> StrategyRuntimeResult:
        definition, preset = _resolve_strategy(request, schedule=schedule)
        if request.model_member_id != model.training_context.model_member_id:
            raise StrategyRuntimeError("strategy_model_member_differs_from_score_dataset")
        if model.score_dataset_id != _single_score_dataset_id(model.scores):
            raise StrategyRuntimeError("strategy_score_dataset_identity_differs_from_rows")
        if "session_date" not in model.scores.columns:
            raise StrategyRuntimeError("strategy_score_schema_is_incomplete")
        identity = _target_identity(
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
        if scores is None:
            session_axis = self._score_session_axes.get(model.score_fingerprint)
            if session_axis is None:
                session_axis = pd.to_datetime(
                    model.scores["session_date"],
                    errors="raise",
                )
                self._score_session_axes[model.score_fingerprint] = session_axis
            scores = _validated_scores(
                model.scores,
                context=context,
                schedule=schedule,
                session_axis=session_axis,
            )
            self._scheduled_scores[score_slice_key] = scores
        scores_by_session = self._scores_by_decision_session.get(score_slice_key)
        if scores_by_session is None:
            scores_by_session = {
                session: frame
                for session, frame in scores.groupby("session_date", sort=False)
            }
            self._scores_by_decision_session[score_slice_key] = scores_by_session
        previous: frozenset[uuid.UUID] = frozenset()
        decisions: list[StrategyTargetDecision] = []
        rows: list[dict[str, object]] = []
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
        for point in schedule.decisions:
            eligible = _eligible_at(
                context,
                point.decision_session,
                variant_key=request.variant_key,
            )
            try:
                session_scores = scores_by_session[point.decision_session]
            except KeyError as error:
                raise StrategyRuntimeError(
                    "strategy_score_lacks_a_decision_session"
                ) from error
            decision_scores = session_scores.loc[
                session_scores["security_sid"].isin({str(value) for value in eligible})
            ].copy()
            if len(decision_scores) != len(eligible):
                raise StrategyRuntimeError("strategy_score_rows_do_not_cover_eligible_population")
            if bool((decision_scores["known_at"] > point.cutoff_at).any()):
                raise StrategyRuntimeError("strategy_score_is_known_after_decision_cutoff")
            decision = _build_decision(
                decision_scores,
                eligible=eligible,
                previous=previous,
                variant_key=request.variant_key,
                target_k=target_k,
                research_mode=request.research_mode,
                selection_buffer=selection_buffer,
                decision_session=point.decision_session,
                execution_session=point.execution_session,
            )
            decisions.append(decision)
            previous = frozenset(item.security_sid for item in decision.positions)
            selected = {item.security_sid: item for item in decision.positions}
            for candidate in decision.candidates:
                position = selected.get(candidate.security_sid)
                rows.append(
                    {
                        "experiment_run_id": str(request.experiment_run_id),
                        "strategy_id": strategy_id,
                        "decision_session": point.decision_session,
                        "security_sid": str(candidate.security_sid),
                        "source_score_dataset_id": str(model.score_dataset_id),
                        "score": candidate.score,
                        "rank": candidate.rank,
                        "candidate_priority": candidate.priority,
                        "selected_at_decision": position is not None,
                        "slot_share": 0.0 if position is None else position.slot_share,
                        "target_weight": 0.0 if position is None else position.target_weight,
                        "retained_by_buffer": candidate.retained_by_buffer,
                        "known_at": point.cutoff_at,
                        "execution_session": point.execution_session,
                    }
                )
        frame = pd.DataFrame(rows)
        _validate_target_frame(frame, expected_decisions=len(schedule.decisions))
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
        )
        self._cache[fingerprint] = result
        return replace(result, targets=result.targets.copy(deep=True))

    def rebind_experiment(
        self,
        result: StrategyRuntimeResult,
        *,
        experiment_run_id: uuid.UUID,
    ) -> StrategyRuntimeResult:
        """Give one cost-neutral target result the identity of a sibling cost branch."""

        request = replace(result.request, experiment_run_id=experiment_run_id)
        definition, preset = _resolve_strategy(request, schedule=result.schedule)
        fingerprint = sha256_hexdigest(
            _target_identity(
                request=request,
                definition=definition,
                preset=preset,
                source_score_dataset_id=result.source_score_dataset_id,
                source_score_fingerprint=result.source_score_fingerprint,
                schedule=result.schedule,
            )
        )
        cached = self._cache.get(fingerprint)
        if cached is not None:
            return replace(cached, reused=True, targets=cached.targets.copy(deep=True))
        target_dataset_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"migratorybird:v0.24:strategy-target:{fingerprint}",
        )
        targets = result.targets.copy(deep=True)
        targets["experiment_run_id"] = str(experiment_run_id)
        rebound = replace(
            result,
            target_dataset_id=target_dataset_id,
            target_fingerprint=fingerprint,
            request=request,
            targets=targets,
            reused=True,
        )
        self._cache[fingerprint] = rebound
        return replace(rebound, targets=rebound.targets.copy(deep=True))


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
        defenses = {
            item.variant_key for item in registry.defenses
        }
        if request.defense_variant_key not in defenses:
            raise StrategyRuntimeError("strategy_defense_variant_is_unknown")
    return definition, preset


def _target_identity(
    *,
    request: StrategyRunRequest,
    definition: ResearchStrategySeed,
    preset: StrategyParameterPresetSeed,
    source_score_dataset_id: uuid.UUID,
    source_score_fingerprint: str,
    schedule: DecisionSchedule,
) -> dict[str, object]:
    return {
        "schema": "migratory_bird.strategy_target.v0.24",
        "experiment_run_id": request.experiment_run_id,
        "strategy_member_id": request.strategy_member_id,
        "model_member_id": request.model_member_id,
        "strategy_definition": (definition.variant_key, definition.version_number),
        "strategy_preset": (preset.preset_key, preset.version_number, preset.parameters),
        "research_mode": request.research_mode,
        "defense_variant_key": request.defense_variant_key,
        "source_score_dataset_id": source_score_dataset_id,
        "source_score_fingerprint": source_score_fingerprint,
        "schedule_id": schedule.schedule_id,
        "schedule_fingerprint": schedule.schedule_fingerprint,
    }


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
    known_sids = {str(value) for value in context.eligible_security_sids}
    if not set(frame["security_sid"]).issubset(known_sids):
        raise StrategyRuntimeError("strategy_score_escaped_run_population")
    return frame


def _eligible_at(
    context: ResolvedRunContext,
    session: date,
    *,
    variant_key: str,
) -> frozenset[uuid.UUID]:
    eligible = {
        item.security_sid
        for item in context.security_eligibility
        if item.selection_eligible
        and _inside(item, session)
        and _instrument_matches(item, variant_key)
    }
    if not eligible:
        raise StrategyRuntimeError("strategy_has_no_eligible_security_on_decision")
    return frozenset(eligible)


def _inside(item: RunSecurityEligibility, session: date) -> bool:
    return (item.effective_from is None or item.effective_from <= session) and (
        item.effective_to is None or session < item.effective_to
    )


def _instrument_matches(item: RunSecurityEligibility, variant_key: str) -> bool:
    normalized = item.instrument_type.lower()
    if variant_key == "cross_section_rank_top_k_etf":
        return normalized in {"etf", "equity_etf", "exchange_traded_fund"}
    if variant_key == "cross_section_rank_top_k_large_cap":
        return normalized in {"stock", "common_stock", "adr", "common_stock_or_adr"}
    raise StrategyRuntimeError(f"strategy_variant_is_unknown:{variant_key}")


def _build_decision(
    scores: pd.DataFrame,
    *,
    eligible: frozenset[uuid.UUID],
    previous: frozenset[uuid.UUID],
    variant_key: str,
    target_k: int,
    research_mode: ResearchMode,
    selection_buffer: str,
    decision_session: date,
    execution_session: date,
) -> StrategyTargetDecision:
    values = pd.to_numeric(scores["score"], errors="coerce").to_numpy(dtype=np.float64)
    missing = scores["missing_reason"].notna().to_numpy()
    rankable_mask = np.isfinite(values) & ~missing
    rankable = scores.loc[rankable_mask, ["security_sid", "score"]].copy()
    eligible_count = len(eligible)
    rankable_count = len(rankable)
    coverage = rankable_count / eligible_count
    minimum = 2 if variant_key.endswith("_etf") else (100 if research_mode == "formal" else 50)
    if eligible_count < minimum:
        raise StrategyRuntimeError("strategy_eligible_count_below_minimum")
    if coverage < 0.9:
        raise StrategyRuntimeError("strategy_rankable_coverage_below_90_percent")
    if rankable_count < target_k:
        raise StrategyRuntimeError("strategy_rankable_count_below_k")
    if variant_key.endswith("_etf") and target_k > rankable_count // 2:
        raise StrategyRuntimeError("strategy_etf_k_exceeds_half_rankable")

    rankable["security_sid"] = rankable["security_sid"].astype(str)
    rankable["score"] = pd.to_numeric(rankable["score"], errors="raise").astype(float)
    rankable = rankable.sort_values(
        ["score", "security_sid"], ascending=[False, True], kind="mergesort"
    ).reset_index(drop=True)
    rankable["rank"] = rankable["score"].rank(method="min", ascending=False).astype("int64")
    previous_text = {str(value) for value in previous}
    buffer_limit = target_k + target_k // 2
    rankable["retained"] = (
        rankable["security_sid"].isin(previous_text)
        & rankable["rank"].le(buffer_limit)
        & (selection_buffer == "half_k")
    )
    priority = rankable.sort_values(
        ["retained", "score", "security_sid"],
        ascending=[False, False, True],
        kind="mergesort",
    )
    candidates = tuple(
        StrategyRankedCandidate(
            security_sid=uuid.UUID(str(row["security_sid"])),
            score=float(row["score"]),
            rank=int(row["rank"]),
            priority=ordinal,
            retained_by_buffer=bool(row["retained"]),
        )
        for ordinal, (_, row) in enumerate(priority.iterrows(), start=1)
    )
    allocations: list[tuple[pd.Series, float]] = []
    remaining = float(target_k)
    for (_, _), group in priority.groupby(["retained", "score"], sort=False, dropna=False):
        if remaining <= 0:
            break
        slots = min(remaining, float(len(group)))
        share = slots / float(len(group))
        allocations.extend((row, share) for _, row in group.iterrows())
        remaining -= slots
    if abs(remaining) > 1e-12:
        raise StrategyRuntimeError("strategy_target_slots_are_not_filled")
    positions = tuple(
        sorted(
            (
                StrategyTargetPosition(
                    security_sid=uuid.UUID(str(row["security_sid"])),
                    score=float(row["score"]),
                    rank=int(row["rank"]),
                    slot_share=share,
                    target_weight=share / float(target_k),
                    retained_by_buffer=bool(row["retained"]),
                )
                for row, share in allocations
            ),
            key=lambda item: str(item.security_sid),
        )
    )
    total = sum(item.target_weight for item in positions)
    if not positions or not np.isclose(total, 1.0, rtol=0.0, atol=1e-12):
        raise StrategyRuntimeError("strategy_target_weights_do_not_sum_to_one")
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


def _validate_target_frame(frame: pd.DataFrame, *, expected_decisions: int) -> None:
    if frame.empty:
        raise StrategyRuntimeError("strategy_target_dataset_is_empty")
    key = ["experiment_run_id", "strategy_id", "decision_session", "security_sid"]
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
    "StrategyRuntime",
    "StrategyRuntimeError",
    "StrategyRuntimeResult",
    "StrategyRankedCandidate",
    "StrategyTargetDecision",
    "StrategyTargetPosition",
]
