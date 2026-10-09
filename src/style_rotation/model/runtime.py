"""Frequency-neutral, experiment-local v0.24 Signal-to-Model runtime.

The runtime assembles one contiguous float64 matrix and shares it across every
model member that uses the same ordered Signal schema. Weekly/monthly are not
accepted inputs: schedules branch only after this module has produced daily
scores.
"""

from __future__ import annotations

import hashlib
import importlib
import uuid
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from time import perf_counter
from typing import Protocol, cast

import numpy as np
import numpy.typing as npt
import pandas as pd

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.run_context import (
    ResolvedRunContext,
    ResolvedRunInputs,
    RunLifecycleEvent,
)
from style_rotation.runtime.trainable_aggregation import FeatureSchema, FittedRegressionModel
from style_rotation.signal.materialization import (
    SignalMaterializationResult,
    load_signal_axes,
)

_DETERMINISTIC_FAMILIES = frozenset(
    {"single_signal_identity", "flat_equal_weight_mean", "hierarchical_weighted_mean"}
)
_MODEL_FOLD_WORKERS = 2
_MISSING_PRIORITY = {
    "quality_rejected": 0,
    "invalid_input": 1,
    "missing_input": 2,
    "insufficient_history": 3,
    "not_computable": 4,
}


class ModelRuntimeError(ValueError):
    """A Model request cannot satisfy the frozen v0.24 contract."""


class _DenseModelAdapter(Protocol):
    adapter_key: str
    adapter_version: str

    def fit_dense(
        self,
        features: npt.NDArray[np.float64],
        target: npt.NDArray[np.float64],
        *,
        feature_schema: FeatureSchema,
        seed: int,
        hyperparameters: Mapping[str, object],
    ) -> FittedRegressionModel: ...

    def predict_array(
        self,
        model: FittedRegressionModel,
        features: npt.NDArray[np.float64],
    ) -> npt.NDArray[np.float64]: ...


@dataclass(frozen=True, slots=True)
class ModelRunRequest:
    model_member_id: str
    family_key: str
    ordered_signal_definition_ids: tuple[str, ...]
    target_key: str | None = None
    training_preset_key: str | None = None
    dimension_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.model_member_id.strip() or not self.family_key.strip():
            raise ModelRuntimeError("model_identity_is_blank")
        if not self.ordered_signal_definition_ids:
            raise ModelRuntimeError("model_requires_signal_inputs")
        if len(self.ordered_signal_definition_ids) != len(set(self.ordered_signal_definition_ids)):
            raise ModelRuntimeError("model_signal_inputs_are_duplicated")
        if self.dimension_keys and len(self.dimension_keys) != len(
            self.ordered_signal_definition_ids
        ):
            raise ModelRuntimeError("model_dimension_recipe_does_not_match_inputs")


@dataclass(frozen=True, slots=True)
class ColumnarWalkForwardFold:
    fold_id: str
    ordinal: int
    train_sessions: tuple[date, ...]
    validation_sessions: tuple[date, ...]
    prediction_sessions: tuple[date, ...]


@dataclass(frozen=True, slots=True)
class ColumnarTrainingContext:
    training_context_id: uuid.UUID
    training_context_fingerprint: str
    model_member_id: str
    family_key: str
    feature_schema_id: str
    population_policy_id: str
    source_signal_dataset_id: uuid.UUID
    ordered_signal_definition_ids: tuple[str, ...]
    sessions: tuple[date, ...]
    row_sessions: npt.NDArray[np.datetime64]
    row_session_ordinals: npt.NDArray[np.int32]
    row_security_sids: npt.NDArray[np.object_]
    features: npt.NDArray[np.float64]
    feature_known_at: npt.NDArray[np.datetime64]
    feature_missing_reasons: npt.NDArray[np.object_]
    target_values: npt.NDArray[np.float64] | None
    target_exit_ordinals: npt.NDArray[np.int64] | None
    target_missing_reasons: npt.NDArray[np.object_] | None = None
    target_maturity_ordinals: npt.NDArray[np.int64] | None = None


@dataclass(frozen=True, slots=True)
class ModelExecutionStats:
    assembly_seconds: float
    fit_seconds: float
    prediction_seconds: float
    total_rows: int
    feature_count: int
    fold_count: int
    fitted_row_count: int
    predicted_row_count: int
    shared_batch_reused: bool
    validation_seconds: float = 0.0
    validated_row_count: int = 0
    fold_planning_seconds: float = 0.0
    batch_preparation_seconds: float = 0.0
    ranking_seconds: float = 0.0
    score_frame_seconds: float = 0.0
    fold_execution_wall_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class ModelStateSummary:
    """Compact fold lineage retained after an experiment-local fit is scored."""

    model_state_id: str
    adapter_key: str
    adapter_version: str
    feature_schema_fingerprint: str
    model_document: Mapping[str, object]
    fold_id: str
    train_row_count: int
    validation_row_count: int
    validation_mean_squared_error: float | None


@dataclass(frozen=True, slots=True)
class ModelRuntimeResult:
    score_dataset_id: uuid.UUID
    score_fingerprint: str
    signal_materialization_id: str
    request: ModelRunRequest
    training_context: ColumnarTrainingContext
    scores: pd.DataFrame
    fitted_states: tuple[ModelStateSummary, ...]
    folds: tuple[ColumnarWalkForwardFold, ...]
    stats: ModelExecutionStats
    reused: bool = False


@dataclass(frozen=True, slots=True)
class PreparedModelRun:
    """An assembled columnar context awaiting its family-specific fit/score step."""

    cache_key: str
    signal_materialization_id: str
    request: ModelRunRequest
    training_context: ColumnarTrainingContext
    assembly_seconds: float
    shared_batch_reused: bool
    cached_result: ModelRuntimeResult | None = None


@dataclass(frozen=True, slots=True)
class _FoldExecutionResult:
    fold: ColumnarWalkForwardFold
    state: ModelStateSummary
    prediction_row_start: int
    prediction_row_stop: int
    scored_rows: npt.NDArray[np.int64]
    scored_values: npt.NDArray[np.float64]
    train_row_count: int
    validation_row_count: int
    predicted_row_count: int
    fit_seconds: float
    validation_seconds: float
    prediction_seconds: float
    batch_preparation_seconds: float
    ranking_seconds: float


class ModelRuntime:
    """One experiment-scoped runtime with exact in-memory context/score reuse."""

    def __init__(self, *, maximum_cache_bytes: int = 256 * 1024**2) -> None:
        if maximum_cache_bytes < 0:
            raise ValueError("invalid_model_cache_budget")
        self._maximum_cache_bytes = maximum_cache_bytes
        self._shared_batches: dict[str, ColumnarTrainingContext] = {}
        self._contexts: dict[str, ColumnarTrainingContext] = {}
        self._results: dict[str, ModelRuntimeResult] = {}
        self._batch_run_contexts: dict[str, str] = {}
        self._request_run_contexts: dict[str, str] = {}

    def run(
        self,
        inputs: ResolvedRunInputs,
        signals: SignalMaterializationResult,
        request: ModelRunRequest,
    ) -> ModelRuntimeResult:
        prepared = self.prepare(inputs, signals, request)
        return self.run_prepared(signals, prepared)

    def prepare(
        self,
        inputs: ResolvedRunInputs,
        signals: SignalMaterializationResult,
        request: ModelRunRequest,
    ) -> PreparedModelRun:
        """Assemble/reuse the shared numeric batch without fitting a model."""

        validate_model_request(request)
        cache_key = sha256_hexdigest(
            {
                "schema": "migratory_bird.model_runtime_request.v0.24",
                "method_semantics": sha256_hexdigest(
                    current_research_method_registry().model_dump(mode="json")
                ),
                "run_context_id": inputs.context.run_context_id,
                "signal_materialization_id": signals.materialization_id,
                "request": request,
            }
        )
        cached = self._results.get(cache_key)
        if cached is not None:
            return PreparedModelRun(
                cache_key=cache_key,
                signal_materialization_id=signals.materialization_id,
                request=request,
                training_context=deepcopy(cached.training_context),
                assembly_seconds=0.0,
                shared_batch_reused=True,
                cached_result=deepcopy(cached),
            )

        assembly_started = perf_counter()
        shared_batch_reused = False
        context = self._contexts.get(cache_key)
        if context is None:
            batch_key = _shared_batch_key(inputs, signals, request)
            shared = self._shared_batches.get(batch_key)
            if shared is None:
                context = assemble_training_context(inputs, signals, request)
                self._shared_batches[batch_key] = context
                self._batch_run_contexts[batch_key] = inputs.context.run_context_id
            else:
                context = _bind_training_context(shared, signals, request)
                shared_batch_reused = True
            self._contexts[cache_key] = context
            self._request_run_contexts[cache_key] = inputs.context.run_context_id
        else:
            shared_batch_reused = True
        assembly_seconds = perf_counter() - assembly_started
        self._trim_cache()
        return PreparedModelRun(
            cache_key=cache_key,
            signal_materialization_id=signals.materialization_id,
            request=request,
            training_context=deepcopy(context),
            assembly_seconds=assembly_seconds,
            shared_batch_reused=shared_batch_reused,
        )

    def run_prepared(
        self,
        signals: SignalMaterializationResult,
        prepared: PreparedModelRun,
    ) -> ModelRuntimeResult:
        """Fit/score one exact prepared context and publish its daily score result."""

        if (
            prepared.signal_materialization_id != signals.materialization_id
            or prepared.request.model_member_id != prepared.training_context.model_member_id
        ):
            raise ModelRuntimeError("prepared_model_context_identity_differs_from_request")
        if prepared.cached_result is not None:
            return replace(deepcopy(prepared.cached_result), reused=True)
        request = prepared.request
        context = prepared.training_context
        if request.family_key in _DETERMINISTIC_FAMILIES:
            result = _run_deterministic(
                signals.factor_materialization.context,
                context,
                request,
                signal_materialization_id=signals.materialization_id,
                assembly_seconds=prepared.assembly_seconds,
                shared_batch_reused=prepared.shared_batch_reused,
            )
        else:
            result = _run_supervised(
                signals.factor_materialization.context,
                context,
                request,
                signal_materialization_id=signals.materialization_id,
                assembly_seconds=prepared.assembly_seconds,
                shared_batch_reused=prepared.shared_batch_reused,
            )
        self._results[prepared.cache_key] = deepcopy(result)
        self._trim_cache()
        return result

    def _trim_cache(self):
        from style_rotation.runtime.reuse_cache import retained_bytes

        while (
            retained_bytes((self._shared_batches, self._contexts, self._results))
            > self._maximum_cache_bytes
        ):
            if self._request_run_contexts:
                key = next(iter(self._request_run_contexts))
                self._request_run_contexts.pop(key)
                self._contexts.pop(key, None)
                self._results.pop(key, None)
            elif self._shared_batches:
                key = next(iter(self._shared_batches))
                self._shared_batches.pop(key)
                self._batch_run_contexts.pop(key, None)
            else:
                self._results.clear()
                break

    def evict_run_context(self, run_context_id: str) -> bool:
        """Release every Model array and result owned by one experiment context."""

        request_keys = tuple(
            key for key, owner in self._request_run_contexts.items() if owner == run_context_id
        )
        batch_keys = tuple(
            key for key, owner in self._batch_run_contexts.items() if owner == run_context_id
        )
        for key in request_keys:
            self._results.pop(key, None)
            self._contexts.pop(key, None)
            self._request_run_contexts.pop(key, None)
        for key in batch_keys:
            self._shared_batches.pop(key, None)
            self._batch_run_contexts.pop(key, None)
        return bool(request_keys or batch_keys)


def validate_model_request(request: ModelRunRequest) -> None:
    registry = current_research_method_registry()
    model = registry.model(request.family_key)
    count = len(request.ordered_signal_definition_ids)
    if not model.minimum_inputs <= count <= model.maximum_inputs:
        raise ModelRuntimeError("model_input_count_is_outside_contract")
    deterministic = model.execution_mode == "deterministic"
    if deterministic:
        if request.target_key is not None or request.training_preset_key is not None:
            raise ModelRuntimeError("deterministic_model_cannot_have_training_axes")
    else:
        if request.target_key not in model.target_keys:
            raise ModelRuntimeError("supervised_model_target_is_not_contract_bound")
        if request.training_preset_key not in model.training_preset_keys:
            raise ModelRuntimeError("supervised_model_preset_is_not_contract_bound")
    if request.family_key == "hierarchical_weighted_mean":
        if not request.dimension_keys or any(not value.strip() for value in request.dimension_keys):
            raise ModelRuntimeError("hierarchical_model_requires_explicit_dimensions")
    elif request.dimension_keys:
        raise ModelRuntimeError("model_dimensions_apply_only_to_hierarchical_mean")


def _shared_batch_key(
    inputs: ResolvedRunInputs,
    signals: SignalMaterializationResult,
    request: ModelRunRequest,
) -> str:
    """Identify reusable numeric arrays without weakening Model-member identity."""

    return sha256_hexdigest(
        {
            "schema": "migratory_bird.shared_model_batch.v0.24",
            "run_context_id": inputs.context.run_context_id,
            "signal_materialization_id": signals.materialization_id,
            "ordered_signal_definition_ids": request.ordered_signal_definition_ids,
            "target_definition_id": request.target_key or "deterministic_no_target",
        }
    )


def _training_context_identity(
    *,
    context: ResolvedRunContext,
    signals: SignalMaterializationResult,
    request: ModelRunRequest,
    sessions: tuple[date, ...],
    feature_schema_id: str,
    population_policy_id: str,
) -> dict[str, object]:
    supervised = request.target_key is not None
    input_revision_ids = (
        str(signals.dataset_id),
        *(str(value) for value in signals.source_factor_dataset_ids),
        *(tuple(str(rid) for rid, _ in context.valuation_source_revisions) if supervised else ()),
    )
    target_outcome_evidence_fingerprints = (
        (
            context.valuation_evidence_fingerprint,
            *(item.evidence_fingerprint for item in context.lifecycle_events),
        )
        if supervised
        else ()
    )
    identity = {
        "model_member_id": request.model_member_id,
        "feature_schema_id": feature_schema_id,
        "target_definition_id": request.target_key or "deterministic_no_target",
        "population_policy_id": population_policy_id,
        "asset_pool_revision_id": context.asset_pool_revision_id,
        "input_revision_ids": input_revision_ids,
        "fold_policy_id": (
            "daily_expanding_126_21_21_v1" if supervised else "deterministic_no_folds"
        ),
        "training_window": (
            sessions[0],
            context.window.first_model_prediction_session,
            sessions[-1],
        ),
        "target_outcome_evidence_fingerprints": target_outcome_evidence_fingerprints,
    }
    policy = current_research_method_registry().runtime_identity_policy
    if set(identity) != set(policy.training_context_identity_fields):
        raise ModelRuntimeError("training_context_identity_fields_differ_from_contract")
    if set(identity) & set(policy.training_context_forbidden_fields):
        raise ModelRuntimeError("training_context_identity_contains_forbidden_field")
    return identity


def _bind_training_context(
    shared: ColumnarTrainingContext,
    signals: SignalMaterializationResult,
    request: ModelRunRequest,
) -> ColumnarTrainingContext:
    identity = _training_context_identity(
        context=signals.factor_materialization.context,
        signals=signals,
        request=request,
        sessions=shared.sessions,
        feature_schema_id=shared.feature_schema_id,
        population_policy_id=shared.population_policy_id,
    )
    fingerprint = sha256_hexdigest(identity)
    return replace(
        shared,
        training_context_id=uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"migratorybird:v0.24:training-context:{fingerprint}",
        ),
        training_context_fingerprint=fingerprint,
        model_member_id=request.model_member_id,
        family_key=request.family_key,
    )


def assemble_training_context(
    inputs: ResolvedRunInputs,
    signals: SignalMaterializationResult,
    request: ModelRunRequest,
) -> ColumnarTrainingContext:
    """Assemble the experiment-local float64 batch once, without row objects."""

    source_context = inputs.context
    factor_context = signals.factor_materialization.context
    expected_context = source_context.bind_factor_dataset_ids(
        signals.factor_materialization.dataset_revision_ids
    )
    if factor_context.run_context_id != expected_context.run_context_id:
        raise ModelRuntimeError("model_signal_context_differs_from_run_inputs")
    context = factor_context
    requested = request.ordered_signal_definition_ids
    if not set(requested).issubset(signals.signal_definition_ids):
        raise ModelRuntimeError("model_signal_dataset_lacks_a_requested_feature")

    calendar = inputs._frame_view("calendar")
    sessions = _calendar_sessions(calendar, context=context)
    session_close_times = _calendar_close_times(
        calendar,
        sessions=sessions,
        context=context,
    )
    row_sessions, row_security_sids = _eligible_grid(context, sessions)
    row_session_ordinals = np.searchsorted(
        np.asarray(sessions, dtype="datetime64[D]"), row_sessions
    ).astype(np.int32)
    row_count = len(row_sessions)
    features = np.full((row_count, len(requested)), np.nan, dtype=np.float64)
    # Only the row-wise maximum availability and highest-priority missing reason
    # cross the Model boundary. Keeping a second row-by-feature object matrix
    # used hundreds of MB on the full S&P 500 history for no semantic benefit.
    known_max = np.full(row_count, np.iinfo(np.int64).min, dtype=np.int64)
    reason_priority = np.full(row_count, len(_MISSING_PRIORITY), dtype=np.int8)
    signal_rows = load_signal_axes(signals)
    security_rows = signal_rows["security_panel"]
    context_rows = signal_rows["global_context"]
    security_ids = {
        str(value)
        for value in security_rows.get("signal_definition_id", pd.Series(dtype=str)).unique()
    }
    context_ids = {
        str(value)
        for value in context_rows.get("signal_definition_id", pd.Series(dtype=str)).unique()
    }

    for column, signal_id in enumerate(requested):
        if signal_id in security_ids:
            values, parsed_known, reasons = _aligned_security_signal(
                security_rows,
                signal_id=signal_id,
                row_sessions=row_sessions,
                row_security_sids=row_security_sids,
            )
        elif signal_id in context_ids:
            values, parsed_known, reasons = _broadcast_context_signal(
                context_rows,
                signal_id=signal_id,
                sessions=sessions,
                row_session_ordinals=row_session_ordinals,
            )
        else:
            raise ModelRuntimeError(f"model_signal_feature_is_absent:{signal_id}")
        features[:, column] = values
        finite = np.isfinite(values)
        if np.any(finite & pd.isna(parsed_known)):
            raise ModelRuntimeError("model_signal_feature_has_no_known_at")
        known_max = np.maximum(known_max, parsed_known.astype("int64"))
        _merge_missing_reasons(
            reason_priority,
            finite=finite,
            reasons=reasons,
        )

    complete = np.isfinite(features).all(axis=1)
    feature_missing_reasons = np.full(row_count, None, dtype=object)
    for reason, priority in _MISSING_PRIORITY.items():
        feature_missing_reasons[(~complete) & (reason_priority == priority)] = reason
    if np.any((~complete) & pd.isna(feature_missing_reasons)):
        raise ModelRuntimeError("model_signal_missing_reason_was_not_resolved")
    feature_known_at = known_max.astype("datetime64[ns]")
    cutoff = np.datetime64(context.knowledge_cutoff_at.replace(tzinfo=None), "ns")
    feature_known_at[pd.isna(feature_known_at)] = cutoff

    feature_schema_id = sha256_hexdigest(
        {
            "schema": "migratory_bird.feature_schema.v0.24",
            "version_number": 2,
            "ordered_signal_definition_ids": requested,
            "missing_policy": "complete_case_fail_closed",
        }
    )
    population_policy_id = sha256_hexdigest(
        {
            "schema": "migratory_bird.model_population.v0.24",
            "asset_pool_revision_id": context.asset_pool_revision_id,
            "security_asset_states": tuple(
                item.identity_document() for item in context.security_asset_states
            ),
        }
    )
    target_values: npt.NDArray[np.float64] | None = None
    target_exit_ordinals: npt.NDArray[np.int64] | None = None
    target_missing_reasons: npt.NDArray[np.object_] | None = None
    target_maturity_ordinals: npt.NDArray[np.int64] | None = None
    if request.target_key is not None:
        horizon = _target_horizon(request.target_key)
        (
            target_values,
            target_exit_ordinals,
            target_missing_reasons,
            target_maturity_ordinals,
        ) = _target_arrays(
            inputs._execution_market_view(),
            sessions=sessions,
            row_session_ordinals=row_session_ordinals,
            row_security_sids=row_security_sids,
            horizon=horizon,
            target_key=request.target_key,
            lifecycle_events=context.lifecycle_events,
            session_close_times=session_close_times,
        )
    identity = _training_context_identity(
        context=context,
        signals=signals,
        request=request,
        sessions=sessions,
        feature_schema_id=feature_schema_id,
        population_policy_id=population_policy_id,
    )
    fingerprint = sha256_hexdigest(identity)
    training_context_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"migratorybird:v0.24:training-context:{fingerprint}",
    )
    for array in (
        row_sessions,
        row_session_ordinals,
        row_security_sids,
        features,
        feature_known_at,
        feature_missing_reasons,
        target_values,
        target_exit_ordinals,
        target_missing_reasons,
        target_maturity_ordinals,
    ):
        if array is not None:
            array.setflags(write=False)
    return ColumnarTrainingContext(
        training_context_id=training_context_id,
        training_context_fingerprint=fingerprint,
        model_member_id=request.model_member_id,
        family_key=request.family_key,
        feature_schema_id=feature_schema_id,
        population_policy_id=population_policy_id,
        source_signal_dataset_id=signals.dataset_id,
        ordered_signal_definition_ids=requested,
        sessions=sessions,
        row_sessions=row_sessions,
        row_session_ordinals=row_session_ordinals,
        row_security_sids=row_security_sids,
        features=features,
        feature_known_at=feature_known_at,
        feature_missing_reasons=feature_missing_reasons,
        target_values=target_values,
        target_exit_ordinals=target_exit_ordinals,
        target_missing_reasons=target_missing_reasons,
        target_maturity_ordinals=target_maturity_ordinals,
    )


def _calendar_sessions(
    frame: pd.DataFrame,
    *,
    context: ResolvedRunContext,
) -> tuple[date, ...]:
    required = {"calendar_key", "session_date"}
    if not required.issubset(frame.columns):
        raise ModelRuntimeError("model_calendar_has_no_session_date")
    local = frame.loc[
        frame["calendar_key"].astype(str).isin(context.calendar_keys),
        ["calendar_key", "session_date"],
    ].copy()
    local["session_date"] = pd.to_datetime(local["session_date"], errors="raise").dt.date
    if local.empty or local.duplicated(["calendar_key", "session_date"]).any():
        raise ModelRuntimeError("model_calendar_is_empty_or_has_duplicate_primary_key")
    counts = local.groupby("session_date", sort=True)["calendar_key"].nunique()
    observed = tuple(
        session for session, count in counts.items() if count == len(context.calendar_keys)
    )
    selected = tuple(
        day
        for day in observed
        if context.window.first_factor_ready_session <= day <= context.window.result_end_session
    )
    if not selected:
        raise ModelRuntimeError("model_calendar_has_no_sessions_in_window")
    return selected


def _eligible_grid(
    context: ResolvedRunContext,
    sessions: tuple[date, ...],
) -> tuple[npt.NDArray[np.datetime64], npt.NDArray[np.object_]]:
    if getattr(context, "unified_investment", None) is not None:
        from style_rotation.experiment.unified_eligibility import eligible_investment_sessions

        eligible = eligible_investment_sessions(context.unified_investment, sessions=sessions)
        pairs = [
            (day, str(sid))
            for day in sessions
            for sid in sorted(eligible, key=str)
            if day in eligible[sid]
        ]
        if not pairs:
            raise ModelRuntimeError("model_population_is_empty")
        return (
            np.asarray([p[0] for p in pairs], dtype="datetime64[D]"),
            np.asarray([p[1] for p in pairs], dtype=object),
        )
    session_array = np.asarray(sessions, dtype="datetime64[D]")
    by_security: dict[str, list[tuple[date | None, date | None]]] = {}
    for item in context.security_asset_states:
        by_security.setdefault(str(item.security_sid).lower(), []).append(
            (item.effective_from, item.effective_to)
        )
    security_ids = tuple(sorted(by_security))
    included = np.zeros((len(sessions), len(security_ids)), dtype=np.bool_)
    for security_ordinal, security_sid in enumerate(security_ids):
        intervals = by_security[security_sid]
        for start, end in intervals:
            start_value = np.datetime64(start or sessions[0], "D")
            end_value = np.datetime64(end, "D") if end is not None else None
            mask = session_array >= start_value
            if end_value is not None:
                mask &= session_array < end_value
            included[:, security_ordinal] |= mask
    session_ordinals, security_ordinals = np.nonzero(included)
    if not len(session_ordinals):
        raise ModelRuntimeError("model_population_is_empty")
    security_array = np.asarray(security_ids, dtype=object)
    return (
        session_array[session_ordinals],
        security_array[security_ordinals],
    )


def _calendar_close_times(
    frame: pd.DataFrame,
    *,
    sessions: tuple[date, ...],
    context: ResolvedRunContext,
) -> npt.NDArray[np.datetime64]:
    required = {"calendar_key", "session_date", "close_at_utc"}
    if not required.issubset(frame.columns):
        raise ModelRuntimeError("model_calendar_has_no_session_close")
    local = frame.loc[
        frame["calendar_key"].astype(str).isin(context.calendar_keys),
        ["calendar_key", "session_date", "close_at_utc"],
    ].copy()
    local["session_date"] = pd.to_datetime(local["session_date"], errors="raise").dt.date
    local["close_at_utc"] = pd.to_datetime(local["close_at_utc"], utc=True, errors="raise")
    if local.duplicated(["calendar_key", "session_date"]).any():
        raise ModelRuntimeError("model_calendar_has_duplicate_session_close")
    indexed = local.groupby("session_date", sort=True)["close_at_utc"].max().reindex(sessions)
    if indexed.isna().any():
        raise ModelRuntimeError("model_calendar_session_close_is_incomplete")
    return cast(
        npt.NDArray[np.datetime64],
        indexed.dt.tz_localize(None).to_numpy(dtype="datetime64[ns]"),
    )


def _aligned_security_signal(
    frame: pd.DataFrame,
    *,
    signal_id: str,
    row_sessions: npt.NDArray[np.datetime64],
    row_security_sids: npt.NDArray[np.object_],
) -> tuple[
    npt.NDArray[np.float64],
    npt.NDArray[np.datetime64],
    npt.NDArray[np.object_],
]:
    """Align one Security Signal, with a zero-index-build canonical fast path."""

    required = {
        "signal_definition_id",
        "security_sid",
        "session_date",
        "value",
        "known_at",
        "missing_reason",
    }
    if not required.issubset(frame.columns):
        raise ModelRuntimeError("model_signal_feature_schema_is_incomplete")
    local = frame.loc[
        frame["signal_definition_id"].astype(str).eq(signal_id),
        ["session_date", "security_sid", "value", "known_at", "missing_reason"],
    ]
    local_sessions = pd.to_datetime(local["session_date"], errors="raise").to_numpy(
        dtype="datetime64[D]"
    )
    local_security = local["security_sid"].astype(str).str.lower().to_numpy(dtype=object)
    if (
        len(local) == len(row_sessions)
        and np.array_equal(local_sessions, row_sessions)
        and np.array_equal(local_security, row_security_sids)
    ):
        return (
            pd.to_numeric(local["value"], errors="coerce").to_numpy(dtype=np.float64),
            _known_at_array(local["known_at"]),
            local["missing_reason"].to_numpy(dtype=object),
        )

    local_index = pd.MultiIndex.from_arrays(
        [pd.to_datetime(local_sessions), local_security],
        names=["session_date", "security_sid"],
    )
    if local_index.has_duplicates:
        raise ModelRuntimeError("model_signal_feature_has_duplicate_rows")
    row_index = pd.MultiIndex.from_arrays(
        [pd.to_datetime(row_sessions), row_security_sids.astype(str)],
        names=local_index.names,
    )
    aligned = local.set_axis(local_index).reindex(row_index)
    return (
        pd.to_numeric(aligned["value"], errors="coerce").to_numpy(dtype=np.float64),
        _known_at_array(aligned["known_at"]),
        aligned["missing_reason"].to_numpy(dtype=object),
    )


def _broadcast_context_signal(
    frame: pd.DataFrame,
    *,
    signal_id: str,
    sessions: tuple[date, ...],
    row_session_ordinals: npt.NDArray[np.int32],
) -> tuple[
    npt.NDArray[np.float64],
    npt.NDArray[np.datetime64],
    npt.NDArray[np.object_],
]:
    """Align once at session grain, then broadcast by integer gather."""

    required = {
        "signal_definition_id",
        "session_date",
        "value",
        "known_at",
        "missing_reason",
    }
    if not required.issubset(frame.columns):
        raise ModelRuntimeError("model_context_signal_schema_is_incomplete")
    local = frame.loc[
        frame["signal_definition_id"].astype(str).eq(signal_id),
        ["session_date", "value", "known_at", "missing_reason"],
    ].copy()
    local["session_date"] = pd.to_datetime(local["session_date"], errors="raise")
    if local["session_date"].duplicated().any():
        raise ModelRuntimeError("model_context_signal_has_duplicate_sessions")
    aligned = local.set_index("session_date").reindex(pd.to_datetime(sessions))
    values = pd.to_numeric(aligned["value"], errors="coerce").to_numpy(dtype=np.float64)
    known = _known_at_array(aligned["known_at"])
    reasons = aligned["missing_reason"].to_numpy(dtype=object)
    return (
        values[row_session_ordinals],
        known[row_session_ordinals],
        reasons[row_session_ordinals],
    )


def _known_at_array(values: pd.Series) -> npt.NDArray[np.datetime64]:
    return cast(
        npt.NDArray[np.datetime64],
        pd.to_datetime(values, utc=True, errors="coerce")
        .dt.tz_localize(None)
        .to_numpy(dtype="datetime64[ns]"),
    )


def _merge_missing_reasons(
    priorities: npt.NDArray[np.int8],
    *,
    finite: npt.NDArray[np.bool_],
    reasons: npt.NDArray[np.object_],
) -> None:
    missing = ~finite
    present = missing & pd.notna(reasons)
    observed = {str(value) for value in reasons[present]}
    invalid = observed - set(_MISSING_PRIORITY)
    if invalid:
        raise ModelRuntimeError(f"model_signal_missing_reason_is_unknown:{sorted(invalid)}")
    fallback = missing & ~present
    priorities[fallback] = np.minimum(priorities[fallback], _MISSING_PRIORITY["missing_input"])
    for reason, priority in _MISSING_PRIORITY.items():
        selected = missing & (reasons == reason)
        priorities[selected] = np.minimum(priorities[selected], priority)


def _target_horizon(target_key: str) -> int:
    registry = current_research_method_registry()
    matches = tuple(item for item in registry.targets if item.target_key == target_key)
    if len(matches) != 1:
        raise ModelRuntimeError("model_target_is_not_unique")
    horizon = matches[0].semantics.get("horizon_sessions")
    if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon < 1:
        raise ModelRuntimeError("model_target_horizon_is_invalid")
    return horizon


def _target_arrays(
    market: pd.DataFrame,
    *,
    sessions: tuple[date, ...],
    row_session_ordinals: npt.NDArray[np.int32],
    row_security_sids: npt.NDArray[np.object_],
    horizon: int,
    lifecycle_events: tuple[RunLifecycleEvent, ...],
    session_close_times: npt.NDArray[np.datetime64],
    target_key: str | None = None,
) -> tuple[
    npt.NDArray[np.float64],
    npt.NDArray[np.int64],
    npt.NDArray[np.object_],
    npt.NDArray[np.int64],
]:
    required = {"security_sid", "session_date", "open_adj"}
    if not required.issubset(market.columns):
        raise ModelRuntimeError("model_target_market_schema_is_incomplete")
    projected = tuple(
        column
        for column in ("security_sid", "session_date", "open_adj", "close_adj", "close_as_traded")
        if column in market.columns
    )
    local = market.loc[:, list(projected)].copy()
    local["security_sid"] = local["security_sid"].astype(str).str.lower()
    local["session_date"] = pd.to_datetime(local["session_date"], errors="raise")
    if local.duplicated(["security_sid", "session_date"]).any():
        raise ModelRuntimeError("model_target_has_multiple_listings_per_security_session")
    security_ids = tuple(sorted({str(value) for value in row_security_sids}))
    opens = local.pivot(index="session_date", columns="security_sid", values="open_adj")
    opens = opens.reindex(index=pd.to_datetime(sessions), columns=security_ids)
    opens = opens.apply(pd.to_numeric, errors="coerce").astype("float64")
    opens = opens.where(np.isfinite(opens) & (opens > 0))
    entry = opens.shift(-1)
    outcome = opens.shift(-(horizon + 1))
    raw = outcome / entry - 1.0
    lifecycle_maturity: dict[tuple[pd.Timestamp, str], int] = {}
    if lifecycle_events:
        indexed_market = local.set_index(["session_date", "security_sid"])
        ordinal_by_day = {day: ordinal for ordinal, day in enumerate(sessions)}
        session_array = np.asarray(sessions, dtype="datetime64[D]")
        for event in lifecycle_events:
            source_sid = str(event.security_sid).lower()
            if source_sid not in raw.columns:
                continue
            for decision_timestamp in raw.index[raw[source_sid].isna() & entry[source_sid].notna()]:
                decision_day = decision_timestamp.date()
                decision_ordinal = ordinal_by_day[decision_day]
                exit_ordinal = decision_ordinal + horizon + 1
                if exit_ordinal >= len(sessions):
                    continue
                entry_day = sessions[decision_ordinal + 1]
                exit_day = sessions[exit_ordinal]
                resolved = _complete_lifecycle_target_return(
                    event,
                    market=indexed_market,
                    entry_day=entry_day,
                    exit_day=exit_day,
                    entry_open=float(entry.at[decision_timestamp, source_sid]),
                )
                if resolved is None:
                    continue
                value, evidence_known_at = resolved
                raw.at[decision_timestamp, source_sid] = value
                known_ordinal = int(
                    np.searchsorted(
                        session_close_times,
                        np.datetime64(evidence_known_at.astimezone(UTC).replace(tzinfo=None), "ns"),
                        side="left",
                    )
                )
                settlement = event.settlement_session
                if settlement is None:
                    raise ModelRuntimeError("model_lifecycle_settlement_disappeared")
                settlement_ordinal = int(
                    np.searchsorted(session_array, np.datetime64(settlement, "D"), side="left")
                )
                lifecycle_maturity[(decision_timestamp, source_sid)] = max(
                    exit_ordinal,
                    known_ordinal,
                    settlement_ordinal,
                )
    ranks = raw.rank(axis=1, method="average", na_option="keep")
    counts = raw.notna().sum(axis=1).astype("float64")
    centered = ranks.sub(1.0).mul(2.0).div(counts.sub(1.0), axis=0).sub(1.0)
    centered = centered.where(counts >= 2, np.nan)
    if target_key is not None:
        target = next(
            t for t in current_research_method_registry().targets if t.target_key == target_key
        )
        transform = target.semantics.get("label_transform")
        if transform == "average_percentile_at_least_0_8_binary":
            centered = ranks.div(counts, axis=0).ge(0.8).astype(float).where(raw.notna())
            centered = centered.where(counts >= 2, np.nan)
        elif transform != "average_rank_centered_minus_one_to_one":
            raise ModelRuntimeError("unsupported_target_label_transform")
    row_ordinals = row_session_ordinals.astype(np.int64, copy=False)
    column_ordinals = opens.columns.get_indexer(row_security_sids.astype(str))
    if np.any(column_ordinals < 0):
        raise ModelRuntimeError("model_target_security_is_not_in_market_projection")
    values = centered.to_numpy(dtype=np.float64, copy=False)[row_ordinals, column_ordinals].copy()
    exit_ordinals = row_ordinals + horizon + 1
    maturity_ordinals = exit_ordinals.copy()
    if lifecycle_maturity:
        for (decision_timestamp, security_sid), maturity_ordinal in lifecycle_maturity.items():
            decision_ordinal = int(
                np.searchsorted(
                    session_array,
                    np.datetime64(decision_timestamp.date(), "D"),
                )
            )
            start = int(np.searchsorted(row_ordinals, decision_ordinal, side="left"))
            stop = int(np.searchsorted(row_ordinals, decision_ordinal, side="right"))
            security_position = int(
                np.searchsorted(row_security_sids[start:stop].astype(str), security_sid)
            )
            position = start + security_position
            if position >= stop or str(row_security_sids[position]) != security_sid:
                raise ModelRuntimeError("model_lifecycle_target_is_outside_observation_cohort")
            maturity_ordinals[position] = maturity_ordinal
    reasons = np.full(len(row_ordinals), None, dtype=object)
    tail = exit_ordinals >= len(sessions)
    values[tail] = np.nan
    reasons[tail] = "target_horizon_incomplete"

    open_values = opens.to_numpy(dtype=np.float64, copy=False)
    entry_values = np.full(len(row_ordinals), np.nan, dtype=np.float64)
    entry_in_window = row_ordinals + 1 < len(sessions)
    entry_values[entry_in_window] = open_values[
        row_ordinals[entry_in_window] + 1,
        column_ordinals[entry_in_window],
    ]
    outcome_values = np.full(len(row_ordinals), np.nan, dtype=np.float64)
    in_window = exit_ordinals < len(sessions)
    outcome_values[in_window] = open_values[exit_ordinals[in_window], column_ordinals[in_window]]
    missing = ~np.isfinite(values) & ~tail
    entry_missing = missing & ~np.isfinite(entry_values)
    outcome_missing = missing & np.isfinite(entry_values) & ~np.isfinite(outcome_values)
    reasons[entry_missing] = "target_entry_price_missing"
    reasons[outcome_missing] = "target_outcome_incomplete"
    cross_section_missing = missing & pd.isna(reasons)
    reasons[cross_section_missing] = "target_cross_section_too_small"
    if np.any(np.isfinite(values) == pd.notna(reasons)):
        raise ModelRuntimeError("model_target_value_xor_missing_reason_failed")
    return values, exit_ordinals, reasons, maturity_ordinals


def _complete_lifecycle_target_return(
    event: RunLifecycleEvent,
    *,
    market: pd.DataFrame,
    entry_day: date,
    exit_day: date,
    entry_open: float,
) -> tuple[float, datetime] | None:
    """Resolve one exact-horizon label from complete terminal settlement evidence."""

    last_trade = event.last_trading_session
    settlement = event.settlement_session
    document = event.settlement_document
    if (
        last_trade is None
        or settlement is None
        or not isinstance(document, dict)
        or entry_day > last_trade
        or settlement > exit_day
        or not np.isfinite(entry_open)
        or entry_open <= 0
    ):
        return None
    legs = document.get("settlement_legs")
    if not isinstance(legs, list) or not legs:
        return None
    declared_count = document.get("settlement_leg_count")
    if declared_count is not None and declared_count != len(legs):
        return None

    source_sid = str(event.security_sid).lower()
    source_close_adj = _target_market_price(market, last_trade, source_sid, "close_adj")
    source_close_traded = _target_market_price(market, last_trade, source_sid, "close_as_traded")
    if source_close_adj is None or source_close_traded is None:
        return None
    settlement_multiple = 0.0
    for leg in legs:
        if not isinstance(leg, dict):
            return None
        kind = leg.get("leg_kind")
        if kind == "cash":
            if (
                leg.get("valuation_policy") != "fixed_cash"
                or leg.get("currency") != "USD"
                or leg.get("target_security_id") is not None
                or leg.get("quantity_per_source_share") is not None
            ):
                return None
            amount = _target_positive_float(leg.get("cash_amount_per_source_share"))
            if amount is None:
                return None
            settlement_multiple += amount / source_close_traded
            continue
        if kind != "successor_security":
            return None
        target_value = leg.get("target_security_id")
        if (
            leg.get("valuation_policy") != "successor_market_value"
            or target_value is None
            or leg.get("cash_amount_per_source_share") is not None
        ):
            return None
        quantity = _target_positive_float(leg.get("quantity_per_source_share"))
        if quantity is None:
            return None
        target_sid = str(target_value).lower()
        target_close_traded = _target_market_price(
            market, settlement, target_sid, "close_as_traded"
        )
        target_close_adj = _target_market_price(market, settlement, target_sid, "close_adj")
        if target_close_traded is None or target_close_adj is None:
            return None
        if exit_day == settlement:
            successor_growth = 1.0
        else:
            target_exit_open = _target_market_price(market, exit_day, target_sid, "open_adj")
            if target_exit_open is None:
                return None
            successor_growth = target_exit_open / target_close_adj
        settlement_multiple += (
            quantity * target_close_traded / source_close_traded * successor_growth
        )
    value = source_close_adj / entry_open * settlement_multiple - 1.0
    if not np.isfinite(value):
        return None
    return float(value), event.known_at


def _target_market_price(
    market: pd.DataFrame,
    session: date,
    security_sid: str,
    field: str,
) -> float | None:
    if field not in market.columns:
        return None
    try:
        value = market.at[(pd.Timestamp(session), security_sid), field]
    except KeyError:
        return None
    if isinstance(value, pd.Series):
        return None
    result = _target_positive_float(value)
    return result


def _target_positive_float(value: object) -> float | None:
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return result if np.isfinite(result) and result > 0 else None


def _build_folds(
    run_context: ResolvedRunContext,
    context: ColumnarTrainingContext,
) -> tuple[ColumnarWalkForwardFold, ...]:
    if (
        context.target_values is None
        or context.target_exit_ordinals is None
        or context.target_maturity_ordinals is None
    ):
        raise ModelRuntimeError("supervised_model_context_has_no_target")
    policy = current_research_method_registry().fold_policies[0]
    ordinal_by_session = {day: index for index, day in enumerate(context.sessions)}
    prediction_sessions = tuple(
        day
        for day in context.sessions
        if run_context.window.first_model_prediction_session
        <= day
        <= run_context.window.result_end_session
    )
    if not prediction_sessions:
        raise ModelRuntimeError("model_prediction_window_is_empty")
    # Rows are session-major. Reduce each columnar block once instead of
    # scanning the complete Security panel once for every session.
    unique_ordinals, starts = np.unique(context.row_session_ordinals, return_index=True)
    target_counts = np.zeros(len(context.sessions), dtype=np.int32)
    maximum_maturity = np.full(len(context.sessions), len(context.sessions), dtype=np.int64)
    target_counts[unique_ordinals] = np.add.reduceat(
        np.isfinite(context.target_values).astype(np.int32), starts
    )
    maximum_maturity[unique_ordinals] = np.maximum.reduceat(
        context.target_maturity_ordinals, starts
    )
    session_ordinals = np.arange(len(context.sessions), dtype=np.int64)

    folds: list[ColumnarWalkForwardFold] = []
    block_size = policy.prediction_groups
    for start in range(0, len(prediction_sessions), block_size):
        prediction = prediction_sessions[start : start + block_size]
        prediction_ordinal = ordinal_by_session[prediction[0]]
        mature_ordinals = np.flatnonzero(
            (session_ordinals < prediction_ordinal)
            & (target_counts >= 2)
            & (maximum_maturity <= prediction_ordinal)
        )
        if policy.embargo_groups:
            mature_ordinals = mature_ordinals[: -policy.embargo_groups]
        if len(mature_ordinals) <= policy.validation_groups:
            raise ModelRuntimeError("model_fold_lacks_validation_history")
        validation_ordinals = mature_ordinals[-policy.validation_groups :]
        validation = tuple(context.sessions[value] for value in validation_ordinals)
        validation_ordinal = int(validation_ordinals[0])
        candidate_train_ordinals = mature_ordinals[: -policy.validation_groups]
        train_ordinals = candidate_train_ordinals[
            maximum_maturity[candidate_train_ordinals] <= validation_ordinal
        ]
        train = tuple(context.sessions[value] for value in train_ordinals)
        if len(train) < policy.minimum_train_groups:
            raise ModelRuntimeError("model_fold_lacks_mature_training_history")
        fingerprint = sha256_hexdigest(
            {
                "training_context_id": context.training_context_id,
                "fold_policy_key": policy.fold_policy_key,
                "ordinal": len(folds),
                "train_sessions": train,
                "validation_sessions": validation,
                "prediction_sessions": prediction,
            }
        )
        folds.append(
            ColumnarWalkForwardFold(
                fold_id=f"fold.{fingerprint[:24]}",
                ordinal=len(folds),
                train_sessions=train,
                validation_sessions=validation,
                prediction_sessions=prediction,
            )
        )
    return tuple(folds)


def aggregate_deterministic_features(
    features: npt.NDArray[np.float64], request: ModelRunRequest
) -> npt.NDArray[np.float64]:
    """One aggregation implementation shared by legacy and framework model assembly."""
    validate_model_request(request)
    complete = np.isfinite(features).all(axis=1)
    scores = np.full(len(features), np.nan, dtype=np.float64)
    if request.family_key == "single_signal_identity":
        scores[complete] = features[complete, 0]
    elif request.family_key == "flat_equal_weight_mean":
        scores[complete] = features[complete].mean(axis=1, dtype=np.float64)
    elif request.family_key == "hierarchical_weighted_mean":
        dimensions = tuple(dict.fromkeys(request.dimension_keys))
        dimension_scores = np.empty((len(features), len(dimensions)), dtype=np.float64)
        for index, dimension in enumerate(dimensions):
            selected = np.asarray(
                [value == dimension for value in request.dimension_keys], dtype=np.bool_
            )
            dimension_scores[:, index] = features[:, selected].mean(axis=1, dtype=np.float64)
        scores[complete] = dimension_scores[complete].mean(axis=1, dtype=np.float64)
    else:
        raise ModelRuntimeError("deterministic_model_family_is_not_implemented")
    return scores


def _run_deterministic(
    run_context: ResolvedRunContext,
    context: ColumnarTrainingContext,
    request: ModelRunRequest,
    *,
    signal_materialization_id: str,
    assembly_seconds: float,
    shared_batch_reused: bool,
) -> ModelRuntimeResult:
    started = perf_counter()
    scores = aggregate_deterministic_features(context.features, request)
    prediction_seconds = perf_counter() - started
    state_fingerprint = sha256_hexdigest(
        {
            "family_key": request.family_key,
            "model_member_id": request.model_member_id,
            "ordered_signal_definition_ids": request.ordered_signal_definition_ids,
            "dimension_keys": request.dimension_keys,
        }
    )
    prediction_mask = _prediction_mask(run_context, context.row_sessions)
    score_frame_started = perf_counter()
    frame = _score_frame(
        run_context,
        context,
        scores=scores,
        prediction_mask=prediction_mask,
        fold_ids=np.full(len(scores), "deterministic", dtype=object),
        state_ids=np.full(len(scores), state_fingerprint, dtype=object),
    )
    score_frame_seconds = perf_counter() - score_frame_started
    score_id, score_fingerprint = _score_identity(
        context,
        model_state_ids=(state_fingerprint,),
        prediction_sessions=_prediction_sessions(run_context, context.sessions),
    )
    frame["score_dataset_id"] = str(score_id)
    return ModelRuntimeResult(
        score_dataset_id=score_id,
        score_fingerprint=score_fingerprint,
        signal_materialization_id=signal_materialization_id,
        request=request,
        training_context=context,
        scores=frame,
        fitted_states=(),
        folds=(),
        stats=ModelExecutionStats(
            assembly_seconds=assembly_seconds,
            fit_seconds=0.0,
            prediction_seconds=prediction_seconds,
            total_rows=len(context.features),
            feature_count=context.features.shape[1],
            fold_count=0,
            fitted_row_count=0,
            predicted_row_count=int(np.isfinite(frame["score"]).sum()),
            shared_batch_reused=shared_batch_reused,
            score_frame_seconds=score_frame_seconds,
        ),
    )


def _run_supervised(
    run_context: ResolvedRunContext,
    context: ColumnarTrainingContext,
    request: ModelRunRequest,
    *,
    signal_materialization_id: str,
    assembly_seconds: float,
    shared_batch_reused: bool,
) -> ModelRuntimeResult:
    if request.training_preset_key is None:
        raise ModelRuntimeError("supervised_model_has_no_training_preset")
    registry = current_research_method_registry()
    preset = registry.training_preset(request.family_key, request.training_preset_key)
    adapter_path = preset.semantics.get("adapter_key")
    if not isinstance(adapter_path, str) or "." not in adapter_path:
        raise ModelRuntimeError("model_adapter_path_is_invalid")
    adapter = _load_adapter(adapter_path)
    expected_adapter_version = preset.semantics.get("adapter_version")
    if (
        adapter.adapter_key != request.family_key
        or adapter.adapter_version != expected_adapter_version
    ):
        raise ModelRuntimeError("model_adapter_identity_differs_from_training_preset")
    feature_schema = FeatureSchema(
        ordered_feature_keys=context.ordered_signal_definition_ids,
        version_number=2,
    )
    fold_planning_started = perf_counter()
    folds = _build_folds(run_context, context)
    fold_planning_seconds = perf_counter() - fold_planning_started
    features = context.features
    targets = context.target_values
    if targets is None or context.target_exit_ordinals is None:
        raise ModelRuntimeError("supervised_model_context_has_no_target")
    ordinal_by_session = {day: index for index, day in enumerate(context.sessions)}
    finite_features = np.isfinite(features).all(axis=1)
    scores = np.full(len(features), np.nan, dtype=np.float64)
    fold_ids = np.full(len(features), None, dtype=object)
    state_ids = np.full(len(features), None, dtype=object)
    states: list[ModelStateSummary] = []
    state_identifiers: list[str] = []
    fitted_rows = 0
    validated_rows = 0
    predicted_rows = 0
    fit_seconds = 0.0
    validation_seconds = 0.0
    prediction_seconds = 0.0
    batch_preparation_seconds = 0.0
    ranking_seconds = 0.0
    hyperparameters = _numeric_hyperparameters(
        cast(Mapping[str, object], preset.semantics.get("hyperparameters", {}))
    )
    seed = preset.semantics.get("seed")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ModelRuntimeError("model_training_seed_is_invalid")

    def execute_fold(fold: ColumnarWalkForwardFold) -> _FoldExecutionResult:
        return _execute_supervised_fold(
            adapter_path=adapter_path,
            fold=fold,
            context=context,
            feature_schema=feature_schema,
            hyperparameters=hyperparameters,
            seed=seed,
            ordinal_by_session=ordinal_by_session,
            finite_features=finite_features,
        )

    fold_execution_started = perf_counter()
    with ThreadPoolExecutor(
        max_workers=min(_MODEL_FOLD_WORKERS, len(folds)),
        thread_name_prefix="migratorybird-v024-model-fold",
    ) as executor:
        fold_results = tuple(executor.map(execute_fold, folds))
    fold_execution_wall_seconds = perf_counter() - fold_execution_started
    for result in fold_results:
        fold = result.fold
        prediction_rows = slice(result.prediction_row_start, result.prediction_row_stop)
        fold_ids[prediction_rows] = fold.fold_id
        state_ids[prediction_rows] = result.state.model_state_id
        scores[result.scored_rows] = result.scored_values
        states.append(result.state)
        state_identifiers.append(result.state.model_state_id)
        fitted_rows += result.train_row_count
        validated_rows += result.validation_row_count
        predicted_rows += result.predicted_row_count
        fit_seconds += result.fit_seconds
        validation_seconds += result.validation_seconds
        prediction_seconds += result.prediction_seconds
        batch_preparation_seconds += result.batch_preparation_seconds
        ranking_seconds += result.ranking_seconds

    requested_prediction_mask = _prediction_mask(run_context, context.row_sessions)
    if np.any(requested_prediction_mask & pd.isna(fold_ids)):
        raise ModelRuntimeError("model_folds_do_not_cover_prediction_window")
    score_frame_started = perf_counter()
    frame = _score_frame(
        run_context,
        context,
        scores=scores,
        prediction_mask=requested_prediction_mask,
        fold_ids=fold_ids,
        state_ids=state_ids,
    )
    score_frame_seconds = perf_counter() - score_frame_started
    score_id, score_fingerprint = _score_identity(
        context,
        model_state_ids=tuple(state_identifiers),
        prediction_sessions=_prediction_sessions(run_context, context.sessions),
    )
    frame["score_dataset_id"] = str(score_id)
    return ModelRuntimeResult(
        score_dataset_id=score_id,
        score_fingerprint=score_fingerprint,
        signal_materialization_id=signal_materialization_id,
        request=request,
        training_context=context,
        scores=frame,
        fitted_states=tuple(states),
        folds=folds,
        stats=ModelExecutionStats(
            assembly_seconds=assembly_seconds,
            fit_seconds=fit_seconds,
            prediction_seconds=prediction_seconds,
            total_rows=len(features),
            feature_count=features.shape[1],
            fold_count=len(folds),
            fitted_row_count=fitted_rows,
            predicted_row_count=predicted_rows,
            shared_batch_reused=shared_batch_reused,
            validation_seconds=validation_seconds,
            validated_row_count=validated_rows,
            fold_planning_seconds=fold_planning_seconds,
            batch_preparation_seconds=batch_preparation_seconds,
            ranking_seconds=ranking_seconds,
            score_frame_seconds=score_frame_seconds,
            fold_execution_wall_seconds=fold_execution_wall_seconds,
        ),
    )


def _execute_supervised_fold(
    *,
    adapter_path: str,
    fold: ColumnarWalkForwardFold,
    context: ColumnarTrainingContext,
    feature_schema: FeatureSchema,
    hyperparameters: Mapping[str, object],
    seed: int,
    ordinal_by_session: Mapping[date, int],
    finite_features: npt.NDArray[np.bool_],
) -> _FoldExecutionResult:
    """Fit and score one independent Fold with its own single-threaded adapter."""

    features = context.features
    targets = context.target_values
    if targets is None:
        raise ModelRuntimeError("supervised_model_context_has_no_target")
    row_ordinals = context.row_session_ordinals
    preparation_seconds = 0.0
    preparation_started = perf_counter()
    train_session_mask = np.zeros(len(context.sessions), dtype=np.bool_)
    train_session_mask[
        np.fromiter(
            (ordinal_by_session[day] for day in fold.train_sessions),
            dtype=np.int32,
            count=len(fold.train_sessions),
        )
    ] = True
    train_last_ordinal = ordinal_by_session[fold.train_sessions[-1]]
    train_row_stop = int(np.searchsorted(row_ordinals, train_last_ordinal, side="right"))
    train_rows = slice(0, train_row_stop)
    train_mask = (
        train_session_mask[row_ordinals[train_rows]]
        & finite_features[train_rows]
        & np.isfinite(targets[train_rows])
    )
    validation_start = ordinal_by_session[fold.validation_sessions[0]]
    validation_end = ordinal_by_session[fold.validation_sessions[-1]]
    validation_row_start = int(np.searchsorted(row_ordinals, validation_start, side="left"))
    validation_row_stop = int(np.searchsorted(row_ordinals, validation_end, side="right"))
    validation_rows = slice(validation_row_start, validation_row_stop)
    validation_mask = finite_features[validation_rows] & np.isfinite(targets[validation_rows])
    prediction_start = ordinal_by_session[fold.prediction_sessions[0]]
    prediction_end = ordinal_by_session[fold.prediction_sessions[-1]]
    prediction_row_start = int(np.searchsorted(row_ordinals, prediction_start, side="left"))
    prediction_row_stop = int(np.searchsorted(row_ordinals, prediction_end, side="right"))
    prediction_rows = slice(prediction_row_start, prediction_row_stop)
    predictable = finite_features[prediction_rows]
    train_features = np.ascontiguousarray(features[train_rows][train_mask], dtype=np.float64)
    train_targets = np.ascontiguousarray(targets[train_rows][train_mask], dtype=np.float64)
    preparation_seconds += perf_counter() - preparation_started
    if len(train_features) < 2:
        raise ModelRuntimeError("model_fold_has_fewer_than_two_training_rows")

    adapter = _load_adapter(adapter_path)
    fit_started = perf_counter()
    fitted = adapter.fit_dense(
        train_features,
        train_targets,
        feature_schema=feature_schema,
        seed=seed,
        hyperparameters=hyperparameters,
    )
    fit_seconds = perf_counter() - fit_started

    validation_count = int(validation_mask.sum())
    validation_mse: float | None = None
    validation_seconds = 0.0
    if validation_count:
        preparation_started = perf_counter()
        validation_features = np.ascontiguousarray(
            features[validation_rows][validation_mask], dtype=np.float64
        )
        validation_targets = targets[validation_rows][validation_mask]
        preparation_seconds += perf_counter() - preparation_started
        validation_started = perf_counter()
        validation_predictions = np.asarray(
            adapter.predict_array(fitted, validation_features), dtype=np.float64
        )
        validation_seconds = perf_counter() - validation_started
        if (
            validation_predictions.shape != (validation_count,)
            or not np.isfinite(validation_predictions).all()
        ):
            raise ModelRuntimeError("model_adapter_validation_prediction_is_malformed")
        validation_errors = validation_predictions - validation_targets
        validation_mse = float(np.mean(validation_errors * validation_errors))

    prediction_seconds = 0.0
    ranking_seconds = 0.0
    scored_rows: list[npt.NDArray[np.int64]] = []
    scored_values: list[npt.NDArray[np.float64]] = []
    if predictable.any():
        preparation_started = perf_counter()
        prediction_features = np.ascontiguousarray(
            features[prediction_rows][predictable], dtype=np.float64
        )
        preparation_seconds += perf_counter() - preparation_started
        prediction_started = perf_counter()
        raw = np.asarray(adapter.predict_array(fitted, prediction_features), dtype=np.float64)
        prediction_seconds = perf_counter() - prediction_started
        if raw.shape != (int(predictable.sum()),) or not np.isfinite(raw).all():
            raise ModelRuntimeError("model_adapter_prediction_is_malformed")
        raw_rows = prediction_row_start + np.flatnonzero(predictable)
        ranking_started = perf_counter()
        for day in fold.prediction_sessions:
            day_ordinal = ordinal_by_session[day]
            raw_positions = np.flatnonzero(row_ordinals[raw_rows] == day_ordinal)
            dated = raw_rows[raw_positions]
            if len(dated) < 2:
                continue
            scored_rows.append(dated.astype(np.int64, copy=False))
            scored_values.append(_centered_rank(raw[raw_positions]))
        ranking_seconds = perf_counter() - ranking_started

    combined_rows = np.concatenate(scored_rows) if scored_rows else np.empty(0, dtype=np.int64)
    combined_values = (
        np.concatenate(scored_values) if scored_values else np.empty(0, dtype=np.float64)
    )
    return _FoldExecutionResult(
        fold=fold,
        state=ModelStateSummary(
            model_state_id=fitted.model_fingerprint,
            adapter_key=fitted.adapter_key,
            adapter_version=fitted.adapter_version,
            feature_schema_fingerprint=fitted.feature_schema_fingerprint,
            model_document=fitted.model_document,
            fold_id=fold.fold_id,
            train_row_count=len(train_features),
            validation_row_count=validation_count,
            validation_mean_squared_error=validation_mse,
        ),
        prediction_row_start=prediction_row_start,
        prediction_row_stop=prediction_row_stop,
        scored_rows=combined_rows,
        scored_values=combined_values,
        train_row_count=len(train_features),
        validation_row_count=validation_count,
        predicted_row_count=len(combined_rows),
        fit_seconds=fit_seconds,
        validation_seconds=validation_seconds,
        prediction_seconds=prediction_seconds,
        batch_preparation_seconds=preparation_seconds,
        ranking_seconds=ranking_seconds,
    )


def _load_adapter(path: str) -> _DenseModelAdapter:
    module_name, class_name = path.rsplit(".", 1)
    try:
        adapter_type = getattr(importlib.import_module(module_name), class_name)
        adapter = adapter_type()
    except (ImportError, AttributeError, TypeError) as error:
        raise ModelRuntimeError(f"model_adapter_cannot_be_loaded:{path}") from error
    if not all(
        callable(getattr(adapter, attribute, None)) for attribute in ("fit_dense", "predict_array")
    ):
        raise ModelRuntimeError("model_adapter_lacks_columnar_interface")
    return cast(_DenseModelAdapter, adapter)


def _numeric_hyperparameters(values: Mapping[str, object]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in values.items():
        if key == "alpha" and isinstance(value, str):
            try:
                result[key] = Decimal(value)
            except ArithmeticError:
                result[key] = value
        else:
            result[key] = value
    return result


def _centered_rank(values: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    ranks = pd.Series(values).rank(method="average").to_numpy(dtype=np.float64)
    if len(values) < 2:
        return np.full(len(values), np.nan, dtype=np.float64)
    return cast(
        npt.NDArray[np.float64],
        2.0 * (ranks - 1.0) / (len(values) - 1.0) - 1.0,
    )


def _prediction_sessions(
    run_context: ResolvedRunContext,
    sessions: tuple[date, ...],
) -> tuple[date, ...]:
    return tuple(
        day
        for day in sessions
        if run_context.window.first_model_prediction_session
        <= day
        <= run_context.window.result_end_session
    )


def _prediction_mask(
    run_context: ResolvedRunContext,
    row_sessions: npt.NDArray[np.datetime64],
) -> npt.NDArray[np.bool_]:
    return (
        row_sessions >= np.datetime64(run_context.window.first_model_prediction_session, "D")
    ) & (row_sessions <= np.datetime64(run_context.window.result_end_session, "D"))


def _score_frame(
    run_context: ResolvedRunContext,
    context: ColumnarTrainingContext,
    *,
    scores: npt.NDArray[np.float64],
    prediction_mask: npt.NDArray[np.bool_],
    fold_ids: npt.NDArray[np.object_],
    state_ids: npt.NDArray[np.object_],
) -> pd.DataFrame:
    row_scores = scores[prediction_mask]
    input_reasons = context.feature_missing_reasons[prediction_mask]
    missing = np.full(len(row_scores), None, dtype=object)
    nonfinite = ~np.isfinite(row_scores)
    missing[nonfinite] = np.where(
        pd.notna(input_reasons[nonfinite]),
        input_reasons[nonfinite],
        "not_computable",
    )
    known = context.feature_known_at[prediction_mask].copy()
    fallback = np.datetime64(run_context.knowledge_cutoff_at.replace(tzinfo=None), "ns")
    known[pd.isna(known)] = fallback
    frame = pd.DataFrame(
        {
            "score_dataset_id": "",
            "model_member_id": context.model_member_id,
            "security_sid": context.row_security_sids[prediction_mask],
            "session_date": context.row_sessions[prediction_mask],
            "score": row_scores,
            "missing_reason": missing,
            "known_at": known,
            "fold_id": fold_ids[prediction_mask],
            "model_state_id": state_ids[prediction_mask],
            "feature_schema_id": context.feature_schema_id,
            "source_signal_dataset_id": str(context.source_signal_dataset_id),
        }
    )
    if frame[["fold_id", "model_state_id"]].isna().any().any():
        raise ModelRuntimeError("model_score_lineage_is_incomplete")
    finite = np.isfinite(pd.to_numeric(frame["score"], errors="coerce"))
    if not bool((finite ^ frame["missing_reason"].notna()).all()):
        raise ModelRuntimeError("model_score_xor_missing_reason_failed")
    if frame.duplicated(["model_member_id", "security_sid", "session_date"]).any():
        raise ModelRuntimeError("model_score_primary_key_is_duplicated")
    # The eligible grid is constructed session-major with canonical Security
    # order and boolean selection preserves that order. Re-sorting nearly two
    # million already-canonical score rows only repeated work after the primary
    # key check.
    return frame


def _score_identity(
    context: ColumnarTrainingContext,
    *,
    model_state_ids: tuple[str, ...],
    prediction_sessions: tuple[date, ...],
) -> tuple[uuid.UUID, str]:
    if not model_state_ids or not prediction_sessions:
        raise ModelRuntimeError("model_score_identity_is_incomplete")
    identity = {
        "training_context_id": context.training_context_id,
        "model_state_ids": model_state_ids,
        "prediction_session_range": (prediction_sessions[0], prediction_sessions[-1]),
    }
    fingerprint = sha256_hexdigest(identity)
    return (
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"migratorybird:v0.24:model-score:{fingerprint}",
        ),
        fingerprint,
    )


__all__ = [
    "ColumnarTrainingContext",
    "ColumnarWalkForwardFold",
    "ModelExecutionStats",
    "ModelRunRequest",
    "ModelRuntime",
    "ModelRuntimeError",
    "ModelRuntimeResult",
    "ModelStateSummary",
    "PreparedModelRun",
    "assemble_training_context",
]


def assemble_aligned_training_context(
    inputs: ResolvedRunInputs,
    request: ModelRunRequest,
    feature_rows: pd.DataFrame,
    *,
    input_fingerprint: str,
) -> ColumnarTrainingContext:
    """Build investment labels for explicitly mapped, already causal source features.

    The derived feature-pack UUID identifies this in-memory assembly, not a published
    Signal Dataset. Its identity retains the upstream fingerprint and matrix bytes.
    """
    validate_model_request(request)
    if request.target_key is None:
        raise ModelRuntimeError("aligned_supervised_target_required")
    context = inputs.context
    calendar = inputs._frame_view("calendar")
    sessions = _calendar_sessions(calendar, context=context)
    closes = _calendar_close_times(calendar, sessions=sessions, context=context)
    days, sids = _eligible_grid(context, sessions)
    ordinals = np.searchsorted(np.asarray(sessions, dtype="datetime64[D]"), days).astype(np.int32)
    requested = request.ordered_signal_definition_ids
    required = {"decision_id", "security_sid", "known_at", *requested}
    if (
        not required <= set(feature_rows)
        or feature_rows.duplicated(["decision_id", "security_sid"]).any()
    ):
        raise ModelRuntimeError("aligned_features_invalid_axes")
    rows = feature_rows.copy()
    rows["decision_id"] = pd.to_datetime(rows.decision_id).dt.date
    rows["security_sid"] = rows.security_sid.astype(str)
    if any(pd.Timestamp(v).tzinfo is None for v in rows.known_at):
        raise ModelRuntimeError("aligned_features_timezone_required")
    index = pd.MultiIndex.from_arrays(
        [pd.to_datetime(days).date, sids], names=["decision_id", "security_sid"]
    )
    rows = rows.set_index(["decision_id", "security_sid"]).reindex(index)
    features = np.ascontiguousarray(rows[list(requested)].to_numpy(dtype=np.float64))
    known = (
        pd.to_datetime(rows.known_at, utc=True)
        .dt.tz_localize(None)
        .to_numpy(dtype="datetime64[ns]", copy=True)
    )
    complete = np.isfinite(features).all(axis=1)
    if np.any(complete & pd.isna(known)) or np.any(known > closes[ordinals]):
        raise ModelRuntimeError("aligned_features_not_known_at_cutoff")
    known[pd.isna(known)] = closes[ordinals][pd.isna(known)]
    missing = np.full(len(complete), None, dtype=object)
    missing[~complete] = "missing_input"
    targets, exits, target_missing, maturity = _target_arrays(
        inputs._execution_market_view(),
        sessions=sessions,
        row_session_ordinals=ordinals,
        row_security_sids=sids,
        horizon=_target_horizon(request.target_key),
        target_key=request.target_key,
        lifecycle_events=context.lifecycle_events,
        session_close_times=closes,
    )
    pack_fingerprint = sha256_hexdigest(
        {
            "schema": "framework_aligned_feature_pack.v1",
            "upstream": input_fingerprint,
            "investment": context.run_context_id,
            "features": requested,
            "matrix": hashlib.sha256(features.tobytes()).hexdigest(),
            "known_at": hashlib.sha256(known.tobytes()).hexdigest(),
        }
    )
    schema_id = sha256_hexdigest(
        {"features": requested, "missing_policy": "complete_case_fail_closed"}
    )
    population_id = sha256_hexdigest({"investment": context.run_context_id, "sessions": sessions})
    fingerprint = sha256_hexdigest({"feature_pack": pack_fingerprint, "request": request})
    for array in (
        days,
        sids,
        ordinals,
        features,
        known,
        missing,
        targets,
        exits,
        target_missing,
        maturity,
    ):
        array.setflags(write=False)
    return ColumnarTrainingContext(
        training_context_id=uuid.uuid5(uuid.NAMESPACE_URL, fingerprint),
        training_context_fingerprint=fingerprint,
        model_member_id=request.model_member_id,
        family_key=request.family_key,
        feature_schema_id=schema_id,
        population_policy_id=population_id,
        source_signal_dataset_id=uuid.uuid5(uuid.NAMESPACE_URL, pack_fingerprint),
        ordered_signal_definition_ids=requested,
        sessions=sessions,
        row_sessions=days,
        row_session_ordinals=ordinals,
        row_security_sids=sids,
        features=features,
        feature_known_at=known,
        feature_missing_reasons=missing,
        target_values=targets,
        target_exit_ordinals=exits,
        target_missing_reasons=target_missing,
        target_maturity_ordinals=maturity,
    )


def run_aligned_supervised_model(
    inputs: ResolvedRunInputs,
    request: ModelRunRequest,
    feature_rows: pd.DataFrame,
    *,
    input_fingerprint: str,
    reuse_cache=None,
) -> ModelRuntimeResult:
    if reuse_cache is not None:
        # Fingerprint the actual aligned feature payload as well as its lineage.
        # Complete request preserves target, preset, feature order and model identity.
        key = sha256_hexdigest(
            {
                "schema": "aligned_model_reuse.v1",
                "method_semantics": sha256_hexdigest(
                    current_research_method_registry().model_dump(mode="json")
                ),
                "methods": current_research_method_registry()
                .model(request.family_key)
                .model_dump(mode="json"),
                "preset": current_research_method_registry()
                .training_preset(request.family_key, request.training_preset_key)
                .model_dump(mode="json"),
                "context": inputs.context.run_context_id,
                "input": input_fingerprint,
                "request": request,
                "columns": tuple(str(c) for c in feature_rows.columns),
                "dtypes": tuple(str(d) for d in feature_rows.dtypes),
                "rows": hashlib.sha256(
                    pd.util.hash_pandas_object(feature_rows, index=True).to_numpy().tobytes()
                ).hexdigest(),
            }
        )
        result, reused = reuse_cache.get_or_compute(
            key,
            lambda: run_aligned_supervised_model(
                inputs, request, feature_rows, input_fingerprint=input_fingerprint
            ),
        )
        return replace(result, reused=reused)
    started = perf_counter()
    prepared = assemble_aligned_training_context(
        inputs, request, feature_rows, input_fingerprint=input_fingerprint
    )
    return _run_supervised(
        inputs.context,
        prepared,
        request,
        signal_materialization_id=input_fingerprint,
        assembly_seconds=perf_counter() - started,
        shared_batch_reused=False,
    )
