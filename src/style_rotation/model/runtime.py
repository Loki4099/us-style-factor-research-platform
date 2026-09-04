"""Frequency-neutral, experiment-local v0.24 Signal-to-Model runtime.

The runtime assembles one contiguous float64 matrix and shares it across every
model member that uses the same ordered Signal schema. Weekly/monthly are not
accepted inputs: schedules branch only after this module has produced daily
scores.
"""

from __future__ import annotations

import importlib
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from time import perf_counter
from typing import Protocol, cast

import numpy as np
import numpy.typing as npt
import pandas as pd

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.run_context import ResolvedRunContext, ResolvedRunInputs
from style_rotation.runtime.trainable_aggregation import FeatureSchema, FittedRegressionModel
from style_rotation.signal.materialization import (
    SignalMaterializationResult,
    load_signal_rows,
)

_DETERMINISTIC_FAMILIES = frozenset(
    {"single_signal_identity", "flat_equal_weight_mean", "hierarchical_weighted_mean"}
)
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


@dataclass(frozen=True, slots=True)
class ModelStateSummary:
    """Compact fold lineage retained after an experiment-local fit is scored."""

    model_state_id: str
    adapter_key: str
    adapter_version: str
    fold_id: str
    train_row_count: int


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


class ModelRuntime:
    """One experiment-scoped runtime with exact in-memory context/score reuse."""

    def __init__(self) -> None:
        self._shared_batches: dict[str, ColumnarTrainingContext] = {}
        self._contexts: dict[str, ColumnarTrainingContext] = {}
        self._results: dict[str, ModelRuntimeResult] = {}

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

        _validate_request(request)
        cache_key = sha256_hexdigest(
            {
                "schema": "migratory_bird.model_runtime_request.v0.24",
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
                training_context=cached.training_context,
                assembly_seconds=0.0,
                shared_batch_reused=True,
                cached_result=cached,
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
            else:
                context = _bind_training_context(shared, signals, request)
                shared_batch_reused = True
            self._contexts[cache_key] = context
        else:
            shared_batch_reused = True
        assembly_seconds = perf_counter() - assembly_started
        return PreparedModelRun(
            cache_key=cache_key,
            signal_materialization_id=signals.materialization_id,
            request=request,
            training_context=context,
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
            or prepared.request.model_member_id
            != prepared.training_context.model_member_id
        ):
            raise ModelRuntimeError("prepared_model_context_identity_differs_from_request")
        if prepared.cached_result is not None:
            return replace(prepared.cached_result, reused=True)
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
        self._results[prepared.cache_key] = result
        return result


def _validate_request(request: ModelRunRequest) -> None:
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
    return {
        "model_member_id": request.model_member_id,
        "feature_schema_id": feature_schema_id,
        "target_definition_id": request.target_key or "deterministic_no_target",
        "population_policy_id": population_policy_id,
        "asset_pool_revision_id": context.asset_pool_revision_id,
        "input_revision_ids": (
            str(signals.dataset_id),
            *(str(value) for value in signals.source_factor_dataset_ids),
        ),
        "fold_policy_id": (
            "daily_expanding_126_21_21_v1"
            if request.target_key is not None
            else "deterministic_no_folds"
        ),
        "training_window": (
            sessions[0],
            context.window.first_model_prediction_session,
            sessions[-1],
        ),
    }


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

    sessions = _calendar_sessions(inputs._frame_view("calendar"), context=context)
    row_sessions, row_security_sids = _eligible_grid(context, sessions)
    row_session_ordinals = np.searchsorted(
        np.asarray(sessions, dtype="datetime64[D]"), row_sessions
    ).astype(np.int32)
    row_index = pd.MultiIndex.from_arrays(
        [pd.to_datetime(row_sessions), row_security_sids.astype(str)],
        names=["session_date", "security_sid"],
    )
    row_count = len(row_index)
    features = np.full((row_count, len(requested)), np.nan, dtype=np.float64)
    # Only the row-wise maximum availability and highest-priority missing reason
    # cross the Model boundary. Keeping a second row-by-feature object matrix
    # used hundreds of MB on the full S&P 500 history for no semantic benefit.
    known_max = np.full(row_count, np.iinfo(np.int64).min, dtype=np.int64)
    reason_priority = np.full(row_count, len(_MISSING_PRIORITY), dtype=np.int8)
    security_rows = load_signal_rows(signals, axis="security_panel")
    context_rows = load_signal_rows(signals, axis="global_context")
    security_ids = set(security_rows.get("signal_definition_id", pd.Series(dtype=str)).astype(str))
    context_ids = set(context_rows.get("signal_definition_id", pd.Series(dtype=str)).astype(str))

    for column, signal_id in enumerate(requested):
        if signal_id in security_ids:
            local = security_rows.loc[security_rows["signal_definition_id"] == signal_id].copy()
            local["security_sid"] = local["security_sid"].astype(str).str.lower()
            local["session_date"] = pd.to_datetime(local["session_date"], errors="raise")
            indexed = local.set_index(["session_date", "security_sid"])
            if indexed.index.has_duplicates:
                raise ModelRuntimeError("model_signal_feature_has_duplicate_rows")
            aligned = indexed.reindex(row_index)
        elif signal_id in context_ids:
            local = context_rows.loc[context_rows["signal_definition_id"] == signal_id].copy()
            local["session_date"] = pd.to_datetime(local["session_date"], errors="raise")
            indexed = local.set_index("session_date")
            if indexed.index.has_duplicates:
                raise ModelRuntimeError("model_context_signal_has_duplicate_sessions")
            # This is the only Context-to-Security broadcast in the research path.
            aligned = indexed.reindex(pd.to_datetime(row_sessions)).reset_index(drop=True)
            aligned.index = row_index
        else:
            raise ModelRuntimeError(f"model_signal_feature_is_absent:{signal_id}")
        values = pd.to_numeric(aligned["value"], errors="coerce").to_numpy(dtype=np.float64)
        features[:, column] = values
        parsed_known = (
            pd.to_datetime(aligned["known_at"], utc=True, errors="coerce")
            .dt.tz_localize(None)
            .to_numpy(dtype="datetime64[ns]")
        )
        finite = np.isfinite(values)
        if np.any(finite & pd.isna(parsed_known)):
            raise ModelRuntimeError("model_signal_feature_has_no_known_at")
        known_max = np.maximum(known_max, parsed_known.astype("int64"))
        _merge_missing_reasons(
            reason_priority,
            finite=finite,
            reasons=aligned["missing_reason"].to_numpy(dtype=object),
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
            "security_eligibility": tuple(
                item.identity_document() for item in context.security_eligibility
            ),
        }
    )
    target_values: npt.NDArray[np.float64] | None = None
    target_exit_ordinals: npt.NDArray[np.int64] | None = None
    if request.target_key is not None:
        horizon = _target_horizon(request.target_key)
        target_values, target_exit_ordinals = _target_arrays(
            inputs._frame_view("valuation_market"),
            sessions=sessions,
            row_index=row_index,
            horizon=horizon,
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
    )


def _calendar_sessions(
    frame: pd.DataFrame,
    *,
    context: ResolvedRunContext,
) -> tuple[date, ...]:
    if "session_date" not in frame.columns:
        raise ModelRuntimeError("model_calendar_has_no_session_date")
    observed = tuple(sorted(set(pd.to_datetime(frame["session_date"], errors="raise").dt.date)))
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
    session_array = np.asarray(sessions, dtype="datetime64[D]")
    by_security: dict[str, list[tuple[date | None, date | None]]] = {}
    for item in context.security_eligibility:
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
    row_index: pd.MultiIndex,
    horizon: int,
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.int64]]:
    required = {"security_sid", "session_date", "open_adj"}
    if not required.issubset(market.columns):
        raise ModelRuntimeError("model_target_market_schema_is_incomplete")
    local = market.loc[:, list(required)].copy()
    local["security_sid"] = local["security_sid"].astype(str).str.lower()
    local["session_date"] = pd.to_datetime(local["session_date"], errors="raise")
    if local.duplicated(["security_sid", "session_date"]).any():
        raise ModelRuntimeError("model_target_has_multiple_listings_per_security_session")
    security_ids = tuple(sorted(set(row_index.get_level_values("security_sid").astype(str))))
    opens = local.pivot(index="session_date", columns="security_sid", values="open_adj")
    opens = opens.reindex(index=pd.to_datetime(sessions), columns=security_ids)
    opens = opens.apply(pd.to_numeric, errors="coerce").astype("float64")
    opens = opens.where(np.isfinite(opens) & (opens > 0))
    raw = opens.shift(-(horizon + 1)) / opens.shift(-1) - 1.0
    ranks = raw.rank(axis=1, method="average", na_option="keep")
    counts = raw.notna().sum(axis=1).astype("float64")
    centered = ranks.sub(1.0).mul(2.0).div(counts.sub(1.0), axis=0).sub(1.0)
    centered = centered.where(counts >= 2, np.nan)
    long = centered.stack(future_stack=True)
    long.index.names = ["session_date", "security_sid"]
    values = long.reindex(row_index).to_numpy(dtype=np.float64, copy=True)
    ordinal_by_session = {day: index for index, day in enumerate(sessions)}
    row_ordinals = np.fromiter(
        (
            ordinal_by_session[pd.Timestamp(value).date()]
            for value in row_index.get_level_values("session_date")
        ),
        dtype=np.int64,
        count=len(row_index),
    )
    exit_ordinals = row_ordinals + horizon + 1
    values[exit_ordinals >= len(sessions)] = np.nan
    return values, exit_ordinals


def _build_folds(
    run_context: ResolvedRunContext,
    context: ColumnarTrainingContext,
) -> tuple[ColumnarWalkForwardFold, ...]:
    if context.target_values is None or context.target_exit_ordinals is None:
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
    maximum_exit = np.full(len(context.sessions), len(context.sessions), dtype=np.int64)
    target_counts[unique_ordinals] = np.add.reduceat(
        np.isfinite(context.target_values).astype(np.int32), starts
    )
    maximum_exit[unique_ordinals] = np.maximum.reduceat(context.target_exit_ordinals, starts)

    folds: list[ColumnarWalkForwardFold] = []
    block_size = policy.prediction_groups
    for start in range(0, len(prediction_sessions), block_size):
        prediction = prediction_sessions[start : start + block_size]
        prediction_ordinal = ordinal_by_session[prediction[0]]
        mature = [
            context.sessions[ordinal]
            for ordinal in range(prediction_ordinal)
            if target_counts[ordinal] >= 2 and maximum_exit[ordinal] <= prediction_ordinal
        ]
        if policy.embargo_groups:
            mature = mature[: -policy.embargo_groups]
        if len(mature) <= policy.validation_groups:
            raise ModelRuntimeError("model_fold_lacks_validation_history")
        validation = tuple(mature[-policy.validation_groups :])
        validation_ordinal = ordinal_by_session[validation[0]]
        train = tuple(
            day
            for day in mature[: -policy.validation_groups]
            if maximum_exit[ordinal_by_session[day]] <= validation_ordinal
        )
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
    features = context.features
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
    frame = _score_frame(
        run_context,
        context,
        scores=scores,
        prediction_mask=prediction_mask,
        fold_ids=np.full(len(scores), "deterministic", dtype=object),
        state_ids=np.full(len(scores), state_fingerprint, dtype=object),
    )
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
    feature_schema = FeatureSchema(
        ordered_feature_keys=context.ordered_signal_definition_ids,
        version_number=2,
    )
    folds = _build_folds(run_context, context)
    features = context.features
    targets = context.target_values
    if targets is None or context.target_exit_ordinals is None:
        raise ModelRuntimeError("supervised_model_context_has_no_target")
    ordinal_by_session = {day: index for index, day in enumerate(context.sessions)}
    row_ordinals = context.row_session_ordinals
    finite_features = np.isfinite(features).all(axis=1)
    scores = np.full(len(features), np.nan, dtype=np.float64)
    fold_ids = np.full(len(features), None, dtype=object)
    state_ids = np.full(len(features), None, dtype=object)
    states: list[ModelStateSummary] = []
    state_identifiers: list[str] = []
    fitted_rows = 0
    predicted_rows = 0
    fit_seconds = 0.0
    prediction_seconds = 0.0
    hyperparameters = _numeric_hyperparameters(
        cast(Mapping[str, object], preset.semantics.get("hyperparameters", {}))
    )
    seed = preset.semantics.get("seed")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ModelRuntimeError("model_training_seed_is_invalid")

    for fold in folds:
        train_session_mask = np.zeros(len(context.sessions), dtype=np.bool_)
        train_session_mask[
            np.fromiter(
                (ordinal_by_session[day] for day in fold.train_sessions),
                dtype=np.int32,
                count=len(fold.train_sessions),
            )
        ] = True
        train_mask = train_session_mask[row_ordinals] & finite_features & np.isfinite(targets)
        prediction_start = ordinal_by_session[fold.prediction_sessions[0]]
        prediction_end = ordinal_by_session[fold.prediction_sessions[-1]]
        prediction_mask = (row_ordinals >= prediction_start) & (row_ordinals <= prediction_end)
        predictable = prediction_mask & finite_features
        train_features = np.ascontiguousarray(features[train_mask], dtype=np.float64)
        train_targets = np.ascontiguousarray(targets[train_mask], dtype=np.float64)
        if len(train_features) < 2:
            raise ModelRuntimeError("model_fold_has_fewer_than_two_training_rows")
        fit_started = perf_counter()
        state = adapter.fit_dense(
            train_features,
            train_targets,
            feature_schema=feature_schema,
            seed=seed,
            hyperparameters=hyperparameters,
        )
        fit_seconds += perf_counter() - fit_started
        states.append(
            ModelStateSummary(
                model_state_id=state.model_fingerprint,
                adapter_key=state.adapter_key,
                adapter_version=state.adapter_version,
                fold_id=fold.fold_id,
                train_row_count=len(train_features),
            )
        )
        state_identifiers.append(state.model_fingerprint)
        fitted_rows += len(train_features)
        fold_ids[prediction_mask] = fold.fold_id
        state_ids[prediction_mask] = state.model_fingerprint
        if predictable.any():
            prediction_features = np.ascontiguousarray(features[predictable], dtype=np.float64)
            prediction_started = perf_counter()
            raw = np.asarray(adapter.predict_array(state, prediction_features), dtype=np.float64)
            prediction_seconds += perf_counter() - prediction_started
            if raw.shape != (int(predictable.sum()),) or not np.isfinite(raw).all():
                raise ModelRuntimeError("model_adapter_prediction_is_malformed")
            raw_rows = np.flatnonzero(predictable)
            for day in fold.prediction_sessions:
                day_ordinal = ordinal_by_session[day]
                raw_positions = np.flatnonzero(row_ordinals[raw_rows] == day_ordinal)
                dated = raw_rows[raw_positions]
                if len(dated) < 2:
                    continue
                dated_raw = raw[raw_positions]
                scores[dated] = _centered_rank(dated_raw)
            predicted_rows += int(np.isfinite(scores[prediction_mask]).sum())

    requested_prediction_mask = _prediction_mask(run_context, context.row_sessions)
    if np.any(requested_prediction_mask & pd.isna(fold_ids)):
        raise ModelRuntimeError("model_folds_do_not_cover_prediction_window")
    frame = _score_frame(
        run_context,
        context,
        scores=scores,
        prediction_mask=requested_prediction_mask,
        fold_ids=fold_ids,
        state_ids=state_ids,
    )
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
        ),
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
    return frame.sort_values(["session_date", "security_sid"], kind="mergesort").reset_index(
        drop=True
    )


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
