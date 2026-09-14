"""Product-owned research evidence for a timing cohort, without live promotion.

Capture while the experiment still exists. Loading replays observations and composed
targets using the stored method, parents and calendar, without registry defaults or
the experiment cache. This archive is not a deployment or a production quality gate.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal, Self, cast
from uuid import UUID

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from style_rotation.catalog.research_contract_types import (
    MarketTimingInputBindingSeed,
    MarketTimingMethodSeed,
)
from style_rotation.core.canonical import canonicalize, sha256_hexdigest
from style_rotation.experiment.run_context import ResolvedRunInputs
from style_rotation.experiment.runtime import ExperimentTaskSnapshot
from style_rotation.experiment.schedule import DecisionSchedule
from style_rotation.model.runtime import ModelRunRequest
from style_rotation.product.promotion import (
    _COST_PROFILES,
    _PATH_COLUMNS,
    ProductPromotionError,
    _evaluation_documents,
    _jsonable,
    _resolve_cohort,
    _selected_signal_bindings,
    _validated_paths,
)
from style_rotation.strategy.market_timing import (
    TimingEvent,
    TimingTargetDecision,
    build_timing_target_decisions,
)
from style_rotation.strategy.runtime import StrategyRunRequest
from style_rotation.strategy.timing_runtime import (
    MarketTimingOverlayResult,
    MarketTimingStream,
    build_market_timing_overlay,
    common_execution_sessions,
)


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class TimingEvidenceParent(_Frozen):
    decision_session: date
    execution_session: date
    asset_weights: tuple[tuple[str, Decimal], ...]

    @model_validator(mode="after")
    def validate_weights(self) -> Self:
        keys = tuple(key for key, _ in self.asset_weights)
        if keys != tuple(sorted(set(keys))):
            raise ValueError("timing_evidence_parent_members_are_not_canonical")
        if any(not key or not value.is_finite() or value < 0 for key, value in self.asset_weights):
            raise ValueError("timing_evidence_parent_weights_are_invalid")
        if sum((weight for _, weight in self.asset_weights), Decimal(0)) > 1:
            raise ValueError("timing_evidence_parent_exceeds_capital")
        return self


class TimingEvidencePathRow(_Frozen):
    session_date: date
    gross_nav: float = Field(gt=0)
    net_nav: float = Field(gt=0)
    benchmark_nav: float = Field(gt=0)
    buy_notional_fraction: float = Field(ge=0)
    sell_notional_fraction: float = Field(ge=0)
    gross_traded_fraction: float = Field(ge=0)
    one_way_turnover: float = Field(ge=0)
    transaction_cost_fraction: float = Field(ge=0)


class TimingEvidenceCostPath(_Frozen):
    cost_profile_key: Literal["standard_10bps_per_side", "stress_20bps_per_side"]
    source_experiment_run_id: UUID
    backtest_result_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    rows: tuple[TimingEvidencePathRow, ...] = Field(min_length=1)


class TimingResearchEvidence(_Frozen):
    schema_version: Literal["timing_research_evidence.v1"] = "timing_research_evidence.v1"
    status: Literal["research_evidence_only"] = "research_evidence_only"
    source_plan_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    contract_release_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    run_context_id: str
    research_context: dict[str, object]
    signal_bindings: tuple[dict[str, object], ...]
    factor_lineage: dict[str, object]
    model_lineage: dict[str, object]
    model_request: ModelRunRequest
    strategy_request: StrategyRunRequest
    schedule: DecisionSchedule
    parent_target_id: UUID
    parent_target_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_targets: tuple[TimingEvidenceParent, ...] = Field(min_length=1)
    calendar_revision_id: UUID
    calendar: tuple[date, ...] = Field(min_length=2)
    method: MarketTimingMethodSeed
    input_binding: MarketTimingInputBindingSeed
    events: tuple[TimingEvent, ...] = Field(min_length=1)
    stream_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    decisions: tuple[TimingTargetDecision, ...]
    overlay_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    cost_paths: tuple[TimingEvidenceCostPath, ...]
    metrics: dict[str, object]
    evaluation_windows: dict[str, object]

    @model_validator(mode="after")
    def validate_reconstruction(self) -> Self:
        if self.strategy_request.defense_variant_key != "none":
            raise ValueError("timing_evidence_contains_another_defense")
        if self.schedule.calendar_revision_id != self.calendar_revision_id:
            raise ValueError("timing_evidence_schedule_calendar_differs")
        if (
            self.research_context.get("contract_release_sha256") != self.contract_release_sha256
            or sha256_hexdigest(self.research_context) != self.run_context_id
        ):
            raise ValueError("timing_evidence_context_identity_differs")
        if tuple(sorted(set(self.calendar))) != self.calendar:
            raise ValueError("timing_evidence_calendar_is_not_canonical")
        event_dates = tuple(event.observation.session_date for event in self.events)
        overlap_events = tuple(
            day for day in event_dates if self.calendar[0] <= day <= self.calendar[-1]
        )
        overlap_calendar = tuple(
            day for day in self.calendar if event_dates[0] <= day <= event_dates[-1]
        )
        if overlap_events != overlap_calendar:
            raise ValueError("timing_evidence_observation_calendar_differs")
        parents = tuple(item.decision_session for item in self.parent_targets)
        if tuple(sorted(set(parents))) != parents:
            raise ValueError("timing_evidence_parent_sessions_are_not_canonical")
        next_sessions = dict(zip(self.calendar[:-1], self.calendar[1:], strict=True))
        schedule = {
            item.decision_session: item.execution_session for item in self.schedule.decisions
        }
        for parent in self.parent_targets:
            if (
                next_sessions.get(parent.decision_session) != parent.execution_session
                or schedule.get(parent.decision_session) != parent.execution_session
            ):
                raise ValueError("timing_evidence_parent_execution_differs")
        restored = self.restore_overlay()
        if restored.stream.fingerprint != self.stream_fingerprint:
            raise ValueError("timing_evidence_stream_identity_differs")
        if restored.decisions != self.decisions or restored.fingerprint != self.overlay_fingerprint:
            raise ValueError("timing_evidence_composed_target_differs")
        if tuple(path.cost_profile_key for path in self.cost_paths) != _COST_PROFILES:
            raise ValueError("timing_evidence_requires_exact_cost_pair")
        frames = [pd.DataFrame([row.model_dump() for row in path.rows]) for path in self.cost_paths]
        # Reuse the canonical promotion economic checks on the copied paths below.
        first, second = frames
        if not first.session_date.equals(second.session_date):
            raise ValueError("timing_evidence_cost_grids_differ")
        dates = tuple(first.session_date)
        if dates != tuple(sorted(set(dates))):
            raise ValueError("timing_evidence_cost_grid_is_not_canonical")
        for column in _PATH_COLUMNS:
            if column not in {"net_nav", "transaction_cost_fraction"} and not first[column].equals(
                second[column]
            ):
                raise ValueError("timing_evidence_cost_neutral_paths_differ")
        return self

    def restore_overlay(self) -> MarketTimingOverlayResult:
        stream = MarketTimingStream(self.input_binding, self.method.rule, self.events)
        first = self.parent_targets[0].decision_session
        executable = set(self.calendar[:-1])
        events = tuple(
            event
            for event in stream.events
            if first <= event.observation.session_date
            and event.observation.session_date in executable
        )
        required = {day for day in executable if day >= first}
        if not required <= {event.observation.session_date for event in events}:
            raise ValueError("timing_evidence_observation_window_is_incomplete")
        decisions = build_timing_target_decisions(
            {parent.decision_session: dict(parent.asset_weights) for parent in self.parent_targets},
            events,
            self.calendar,
            self.method.allocation,
        )
        return MarketTimingOverlayResult(
            self.run_context_id,
            self.parent_target_id,
            self.parent_target_fingerprint,
            self.calendar_revision_id,
            self.method,
            stream,
            decisions,
        )

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


def capture_timing_evidence(
    snapshot: ExperimentTaskSnapshot,
    *,
    source_experiment_run_id: UUID,
    inputs: ResolvedRunInputs,
) -> TimingResearchEvidence:
    """Copy an exact completed 10/20 bps cohort, checking its original executable inputs."""
    result = snapshot.result
    if (
        snapshot.status != "completed"
        or result is None
        or not snapshot.promotion_allowed
        or result.branch_failures
    ):
        raise ProductPromotionError("product_promotion_requires_complete_experiment")
    if inputs.context.run_context_id != result.context.run_context_id:
        raise ProductPromotionError("timing_evidence_inputs_belong_to_another_context")
    cohort = _resolve_cohort(result.cells, source_experiment_run_id)
    selected = cohort[0]
    timing = selected.timing
    if timing is None:
        raise ProductPromotionError("timing_evidence_requires_timing_cohort")
    for cell in cohort:
        expected = build_market_timing_overlay(inputs, cell.strategy, timing.stream, timing.method)
        if expected != cell.timing:
            raise ProductPromotionError("timing_evidence_overlay_differs_from_inputs")
    paths = _validated_paths(cohort)
    parents = []
    for parent in selected.strategy.decisions:
        weights = {
            str(position.security_sid): Decimal(str(position.target_weight))
            for position in parent.positions
        }
        if len(weights) != len(parent.positions):
            raise ProductPromotionError("timing_evidence_duplicate_parent_members")
        excess = sum(weights.values(), Decimal(0)) - 1
        if excess > Decimal("1e-12"):
            raise ProductPromotionError("timing_evidence_parent_exceeds_capital")
        if excess > 0:
            largest = max(weights, key=lambda key: (weights[key], key))
            weights[largest] -= excess
        parents.append(
            TimingEvidenceParent(
                decision_session=parent.decision_session,
                execution_session=parent.execution_session,
                asset_weights=tuple(sorted(weights.items())),
            )
        )
    metrics, windows = _evaluation_documents(cohort)
    return TimingResearchEvidence(
        source_plan_fingerprint=result.plan_fingerprint,
        contract_release_sha256=result.context.contract_release_sha256,
        run_context_id=result.context.run_context_id,
        research_context=canonicalize(result.context.identity_document()),
        signal_bindings=_selected_signal_bindings(
            result.signals.manifest_path,
            materialization_id=result.signals.materialization_id,
            dataset_id=result.signals.dataset_id,
            ordered_signal_definition_ids=selected.strategy.source_model_request.ordered_signal_definition_ids,
        ),
        factor_lineage=cast(
            dict[str, object],
            _jsonable(
                {
                    "materialization_id": result.factors.materialization_id,
                    "factor_registry_fingerprint": result.factors.factor_registry_fingerprint,
                    "definition_ids": result.factors.definition_ids,
                    "dataset_revision_ids": result.factors.dataset_revision_ids,
                    "timing_input": timing.stream.binding.model_dump(mode="json"),
                }
            ),
        ),
        model_lineage=cast(
            dict[str, object],
            _jsonable(
                {
                    "score_dataset_id": selected.strategy.source_score_dataset_id,
                    "score_fingerprint": selected.strategy.source_score_fingerprint,
                    "training_context_id": selected.strategy.source_training_context_id,
                    "signal_materialization_id": selected.strategy.signal_materialization_id,
                }
            ),
        ),
        model_request=selected.strategy.source_model_request,
        strategy_request=selected.strategy.request,
        schedule=selected.strategy.schedule,
        parent_target_id=timing.parent_target_id,
        parent_target_fingerprint=timing.parent_target_fingerprint,
        parent_targets=tuple(parents),
        calendar_revision_id=timing.calendar_revision_id,
        calendar=common_execution_sessions(inputs),
        method=timing.method,
        input_binding=timing.stream.binding,
        events=timing.stream.events,
        stream_fingerprint=timing.stream.fingerprint,
        decisions=timing.decisions,
        overlay_fingerprint=timing.fingerprint,
        cost_paths=tuple(
            TimingEvidenceCostPath(
                cost_profile_key=cast(
                    Literal["standard_10bps_per_side", "stress_20bps_per_side"],
                    cell.backtest.request.cost_profile_key,
                ),
                source_experiment_run_id=cell.experiment_run_id,
                backtest_result_fingerprint=cell.backtest.result_fingerprint,
                rows=tuple(
                    TimingEvidencePathRow.model_validate(row)
                    for row in paths[cell.backtest.request.cost_profile_key].to_dict(
                        orient="records"
                    )
                ),
            )
            for cell in cohort
        ),
        metrics=metrics,
        evaluation_windows=windows,
    )


class TimingEvidenceStore:
    """Content-addressed copied evidence. The caller retains the expected fingerprint."""

    def __init__(self, root: Path) -> None:
        self.root = _resolved_path(root)

    def load(self, fingerprint: str) -> TimingResearchEvidence:
        path = self._path(fingerprint)
        evidence = TimingResearchEvidence.model_validate_json(path.read_bytes())
        if evidence.fingerprint != fingerprint:
            raise ValueError("timing_evidence_payload_identity_differs")
        return evidence

    def save(self, evidence: TimingResearchEvidence) -> Path:
        # Revalidate even model_copy-created instances before any filesystem writes.
        evidence = TimingResearchEvidence.model_validate_json(evidence.model_dump_json())
        target = self._path(evidence.fingerprint)
        if target.exists():
            self.load(evidence.fingerprint)
            return target
        self.root.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(
            prefix=".timing-evidence-", suffix=".tmp", dir=self.root
        )
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as output:
                json.dump(
                    evidence.model_dump(mode="json"),
                    output,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            # An atomic hard-link publishes without overwriting a concurrent archive.
            try:
                os.link(temporary, target)
            except FileExistsError:
                self.load(evidence.fingerprint)
        finally:
            temporary.unlink(missing_ok=True)
        return target

    def _path(self, fingerprint: str) -> Path:
        if len(fingerprint) != 64 or any(
            character not in "0123456789abcdef" for character in fingerprint
        ):
            raise ValueError("timing_evidence_fingerprint_is_invalid")
        target = _resolved_path(self.root / f"{fingerprint}.json")
        if not target.is_relative_to(self.root):
            raise ValueError("timing_evidence_path_escapes_root")
        return target


def _resolved_path(path: Path) -> Path:
    resolved = str(path.resolve())
    # Windows can return the extended namespace when a concurrent writer creates
    # the leaf during resolve(). Compare both paths in the same namespace.
    if os.name == "nt" and resolved.startswith("\\\\?\\"):
        resolved = resolved[4:]
        if resolved.startswith("UNC\\"):
            resolved = "\\\\" + resolved[4:]
    return Path(resolved)
