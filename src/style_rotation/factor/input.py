"""Build formula-visible inputs only from a resolved v0.24 run bundle."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date
from typing import cast

import numpy as np
import pandas as pd

from style_rotation.experiment.run_context import ResolvedRunContext, ResolvedRunInputs
from style_rotation.factor.expression_runtime import ExpressionRuntime
from style_rotation.factor.library_contracts import (
    ExpressionNode,
    FactorDefinition,
    FactorRegistry,
    TradableAssetType,
    walk_expression,
)

_RECURSIVE_HISTORY_OPERATORS = frozenset({"EMAWithSMASeed", "WilderRSI"})


class FactorInputError(ValueError):
    """A selected Factor cannot be built from the exact Asset Pool bindings."""


@dataclass(frozen=True, slots=True)
class FactorRuntimeInputs:
    values: dict[str, pd.Series]
    availability: dict[str, pd.Series]
    calendar_sessions: pd.DatetimeIndex
    security_index: pd.MultiIndex
    evaluator: ExpressionRuntime


@dataclass(slots=True)
class FactorInputWorkspace:
    """One-request normalized inputs shared by every applicable-asset runtime group."""

    bundle: ResolvedRunInputs
    calendar_sessions: pd.DatetimeIndex
    calendar_close: pd.Series
    valuation_market: pd.DataFrame
    reference_cache: dict[tuple[str, ...], tuple[pd.Series, pd.Series]]


def build_factor_input_workspace(
    bundle: ResolvedRunInputs,
    *,
    calculation_start: date | None = None,
    calculation_end: date | None = None,
) -> FactorInputWorkspace:
    calendar_frame = bundle._frame_view("calendar")
    return FactorInputWorkspace(
        bundle=bundle,
        calendar_sessions=_calendar(calendar_frame),
        calendar_close=_calendar_close(calendar_frame),
        valuation_market=_normalized_market(
            bundle._frame_view("valuation_market"),
            calculation_start=calculation_start,
            calculation_end=calculation_end,
        ),
        reference_cache={},
    )


def build_factor_runtime_inputs(
    bundle: ResolvedRunInputs | FactorInputWorkspace,
    *,
    registry: FactorRegistry,
    definitions: tuple[FactorDefinition, ...],
    applicable_asset_types: frozenset[TradableAssetType] | None,
    calculation_start: date | None = None,
    calculation_end: date | None = None,
) -> FactorRuntimeInputs:
    """Resolve only the fields reached by the selected expression closure."""

    workspace = (
        bundle if isinstance(bundle, FactorInputWorkspace) else build_factor_input_workspace(bundle)
    )
    required_keys = set().union(*(_field_keys(item.raw_expression) for item in definitions))
    derived = {item.derived_key: item for item in registry.input_contract.derived_inputs}
    required_derived: set[str] = set()
    pending = list(sorted(required_keys.intersection(derived)))
    while pending:
        key = pending.pop()
        if key in required_derived:
            continue
        required_derived.add(key)
        sources = _field_keys(derived[key].expression)
        required_keys.update(sources)
        pending.extend(sorted(sources.intersection(derived) - required_derived))

    calendar = _slice_calendar(
        workspace.calendar_sessions,
        calculation_start=calculation_start,
        calculation_end=calculation_end,
    )
    calendar_close = workspace.calendar_close.reindex(calendar)
    market, market_availability = _security_market(
        workspace.valuation_market,
        calendar_sessions=calendar,
        calendar_close=calendar_close,
        context=workspace.bundle.context,
        applicable_asset_types=applicable_asset_types,
    )
    values: dict[str, pd.Series] = {}
    availability: dict[str, pd.Series] = {}
    security_index = market.index
    binding_by_key = {item.input_key: item for item in registry.input_contract.input_bindings}
    for key in sorted(required_keys - required_derived):
        binding = binding_by_key.get(key)
        if binding is None:
            raise FactorInputError(f"factor_input_is_not_contract_bound:{key}")
        if key == "eligible_universe.close_adj" or key in market.columns:
            column = "close_adj" if key == "eligible_universe.close_adj" else binding.field_name
            if column not in market.columns:
                raise FactorInputError(f"factor_market_field_is_missing:{column}")
            values[key] = _numeric_series(market[column], key=key)
            availability[key] = market_availability.copy()
            continue
        role = binding.dataset_role
        if role not in workspace.bundle.roles:
            raise FactorInputError(f"factor_input_role_not_bound:{role}:{key}")
        revision = workspace.bundle.context.binding(role)
        reference_key = (
            role,
            binding.field_name,
            binding.subject_security_key or "",
            binding.dataset_subject_key or "",
            binding.subject_resolution,
            str(revision.dataset_revision_id),
            revision.revision_fingerprint,
            workspace.bundle.context.market_execution_environment_key,
            calendar[0].date().isoformat(),
            calendar[-1].date().isoformat(),
        )
        cached_reference = workspace.reference_cache.get(reference_key)
        if cached_reference is None:
            cached_reference = _reference_series(
                workspace.bundle._frame_view(role),
                role=role,
                field_name=binding.field_name,
                calendar_sessions=calendar,
                calendar_close=calendar_close,
            )
            workspace.reference_cache[reference_key] = cached_reference
        reference, known = cached_reference
        values[key] = reference
        availability[key] = known

    evaluator = ExpressionRuntime(values)
    unresolved = set(required_derived)
    while unresolved:
        progressed = False
        for key in sorted(unresolved):
            specification = derived[key]
            sources = _field_keys(specification.expression)
            if not sources.issubset(values):
                continue
            evaluated = evaluator.evaluate(specification.expression)
            if not isinstance(evaluated, pd.Series):
                raise FactorInputError(f"factor_derived_input_is_not_series:{key}")
            values[key] = evaluated
            availability[key] = _maximum_availability(
                tuple(availability[source] for source in sorted(sources)),
                target_index=evaluated.index,
            )
            evaluator.bind_input(key, evaluated)
            unresolved.remove(key)
            progressed = True
            break
        if not progressed:
            raise FactorInputError(f"factor_derived_input_dependency_cycle:{sorted(unresolved)}")

    return FactorRuntimeInputs(
        values=values,
        availability=availability,
        calendar_sessions=calendar,
        security_index=security_index,
        evaluator=evaluator,
    )


def factor_runtime_start(
    calendar_sessions: pd.DatetimeIndex,
    *,
    computation_start: date,
    definitions: tuple[FactorDefinition, ...],
    registry: FactorRegistry,
) -> date:
    """Return the earliest input session required for exact output at computation_start."""

    if any(definition_requires_full_history(registry, item) for item in definitions):
        return cast(date, calendar_sessions[0].date())
    position = int(calendar_sessions.searchsorted(pd.Timestamp(computation_start), side="left"))
    history = max(item.history.input_history_sessions for item in definitions)
    return cast(date, calendar_sessions[max(0, position - history)].date())


def definition_requires_full_history(
    registry: FactorRegistry, definition: FactorDefinition
) -> bool:
    derived = {item.derived_key: item for item in registry.input_contract.derived_inputs}
    expressions = [definition.raw_expression]
    reached: set[str] = set()
    pending = list(_field_keys(definition.raw_expression).intersection(derived))
    while pending:
        key = pending.pop()
        if key in reached:
            continue
        reached.add(key)
        expression = derived[key].expression
        expressions.append(expression)
        pending.extend(_field_keys(expression).intersection(derived) - reached)
    return any(
        node.op in _RECURSIVE_HISTORY_OPERATORS
        for expression in expressions
        for node in walk_expression(expression)
    )


def definition_field_keys(definition: FactorDefinition) -> tuple[str, ...]:
    return tuple(sorted(_field_keys(definition.raw_expression)))


def maximum_definition_availability(
    runtime: FactorRuntimeInputs,
    *,
    definition: FactorDefinition,
    output_index: pd.MultiIndex,
    asset_pool_known_at: pd.Timestamp,
) -> pd.Series:
    fields = definition_field_keys(definition)
    sources = tuple(runtime.availability[key] for key in fields)
    result = _maximum_availability(sources, target_index=output_index)
    del asset_pool_known_at
    # Include delayed historical observations used by the formula. The declared
    # input-history envelope is conservative for sparse lags; EMA uses all history.
    recursive = any(
        n.op in _RECURSIVE_HISTORY_OPERATORS for n in walk_expression(definition.raw_expression)
    )
    pieces: list[pd.Series] = []
    for _, group in result.groupby(level=0, sort=False):
        numeric = pd.Series(pd.DatetimeIndex(group).as_unit("us").asi8, index=group.index)
        maxima = (
            numeric.cummax()
            if recursive
            else numeric.rolling(definition.history.input_history_sessions + 1, min_periods=1).max()
        )
        pieces.append(
            pd.Series(pd.to_datetime(maxima.to_numpy(), unit="us", utc=True), index=group.index)
        )
    return pd.concat(pieces).reindex(output_index)


def definition_current_input_validity(
    runtime: FactorRuntimeInputs,
    *,
    definition: FactorDefinition,
    output_index: pd.MultiIndex,
) -> pd.Series:
    fields = definition_field_keys(definition)
    valid = pd.Series(True, index=output_index, dtype="bool")
    for key in fields:
        source = runtime.values[key]
        numeric = pd.to_numeric(source, errors="coerce")
        source_valid = numeric.notna() & np.isfinite(numeric)
        valid &= _align_validity_to_output(source_valid, output_index)
    return valid


def _calendar(frame: pd.DataFrame) -> pd.DatetimeIndex:
    if "session_date" not in frame.columns:
        raise FactorInputError("factor_calendar_has_no_session_date")
    sessions = pd.DatetimeIndex(pd.to_datetime(frame["session_date"], errors="raise"))
    if sessions.tz is not None:
        sessions = sessions.tz_localize(None)
    sessions = pd.DatetimeIndex(sorted(set(sessions)), name="session_date")
    if sessions.empty:
        raise FactorInputError("factor_calendar_is_empty")
    return sessions


def _calendar_close(frame: pd.DataFrame) -> pd.Series:
    required = {"session_date", "close_at_utc"}
    if not required.issubset(frame.columns):
        raise FactorInputError("factor_calendar_has_no_close_timestamp")
    local = frame.loc[:, sorted(required)].copy()
    local["session_date"] = pd.to_datetime(local["session_date"], errors="raise").dt.tz_localize(
        None
    )
    local["close_at_utc"] = pd.to_datetime(local["close_at_utc"], errors="raise", utc=True)
    return local.groupby("session_date", sort=True)["close_at_utc"].max()


def _slice_calendar(
    calendar: pd.DatetimeIndex,
    *,
    calculation_start: date | None,
    calculation_end: date | None,
) -> pd.DatetimeIndex:
    start = pd.Timestamp(calculation_start or calendar[0].date())
    end = pd.Timestamp(calculation_end or calendar[-1].date())
    result = calendar[(calendar >= start) & (calendar <= end)]
    if result.empty:
        raise FactorInputError("factor_calculation_window_has_no_calendar_sessions")
    return result


def _normalized_market(
    frame: pd.DataFrame,
    *,
    calculation_start: date | None,
    calculation_end: date | None,
) -> pd.DataFrame:
    required = {"security_sid", "session_date", "source_as_of_at"}
    if not required.issubset(frame.columns):
        missing = sorted(required - set(frame.columns))
        raise FactorInputError(f"factor_valuation_market_fields_are_missing:{missing}")
    sessions = pd.to_datetime(frame["session_date"], errors="raise")
    if sessions.dt.tz is not None:
        sessions = sessions.dt.tz_localize(None)
    selector = pd.Series(True, index=frame.index)
    if calculation_start is not None:
        selector &= sessions >= pd.Timestamp(calculation_start)
    if calculation_end is not None:
        selector &= sessions <= pd.Timestamp(calculation_end)
    local = frame.loc[selector].copy()
    if local.empty:
        raise FactorInputError("factor_valuation_market_has_no_calculation_rows")
    local["security_sid"] = local["security_sid"].astype(str).str.lower()
    local["session_date"] = sessions.loc[selector]
    if local.duplicated(["security_sid", "session_date"]).any():
        raise FactorInputError("factor_valuation_market_has_duplicate_security_sessions")
    return local.set_index(["security_sid", "session_date"]).sort_index()


def _security_market(
    frame: pd.DataFrame,
    *,
    calendar_sessions: pd.DatetimeIndex,
    calendar_close: pd.Series,
    context: ResolvedRunContext,
    applicable_asset_types: frozenset[TradableAssetType] | None,
) -> tuple[pd.DataFrame, pd.Series]:
    if frame.index.names != ["security_sid", "session_date"]:
        raise FactorInputError("factor_valuation_market_is_not_workspace_normalized")
    security_parts: list[np.ndarray] = []
    session_parts: list[np.ndarray] = []
    by_security: dict[str, list[tuple[pd.Timestamp, pd.Timestamp, bool]]] = {}
    if getattr(context, "unified_investment", None) is not None:
        # Reindex the complete calendar, retaining missing rows as NaNs. Removing
        # them would falsely join two disconnected warm-up histories.
        allowed = {
            i.security_sid
            for i in context.security_asset_states
            if applicable_asset_types is None or i.instrument_family in applicable_asset_types
        }
        q = context.unified_investment.qualification
        for sid in q.selection.security_sids:
            if sid in allowed:
                by_security[str(sid)] = [
                    (pd.Timestamp(q.sessions[0]), pd.Timestamp(q.sessions[-1]), False)
                ]
    else:
        for item in context.security_asset_states:
            if not item.population_available:
                continue
            if (
                applicable_asset_types is not None
                and item.instrument_family not in applicable_asset_types
            ):
                continue
            start = pd.Timestamp(item.effective_from or context.window.input_history_start)
            end = pd.Timestamp(item.effective_to or context.window.result_end_session)
            start = max(start, pd.Timestamp(context.window.input_history_start))
            end = min(end, pd.Timestamp(context.window.result_end_session))
            if start <= end:
                end_is_exclusive = (
                    item.effective_to is not None
                    and item.effective_to <= context.window.result_end_session
                )
                by_security.setdefault(str(item.security_sid).lower(), []).append(
                    (start, end, end_is_exclusive)
                )
    for security_sid, intervals in sorted(by_security.items()):
        included = np.zeros(len(calendar_sessions), dtype="bool")
        for start, end, end_is_exclusive in intervals:
            end_mask = calendar_sessions < end if end_is_exclusive else calendar_sessions <= end
            included |= (calendar_sessions >= start) & end_mask
        sessions = calendar_sessions[included]
        if len(sessions):
            security_parts.append(np.repeat(security_sid, len(sessions)))
            session_parts.append(sessions.to_numpy())
    if not security_parts:
        raise FactorInputError("factor_valuation_market_has_no_calendar_aligned_rows")
    grid = pd.MultiIndex.from_arrays(
        [np.concatenate(security_parts), np.concatenate(session_parts)],
        names=["security_sid", "session_date"],
    )
    local = frame.reindex(grid)
    session_dates = pd.DatetimeIndex(grid.get_level_values("session_date"))
    known = pd.Series(calendar_close.reindex(session_dates).to_numpy(), index=grid)
    if known.isna().any():
        raise FactorInputError("factor_calendar_close_does_not_cover_market_grid")
    return local, known


def _reference_series(
    frame: pd.DataFrame,
    *,
    role: str,
    field_name: str,
    calendar_sessions: pd.DatetimeIndex,
    calendar_close: pd.Series,
) -> tuple[pd.Series, pd.Series]:
    if field_name not in frame.columns:
        raise FactorInputError(f"factor_reference_field_is_missing:{role}:{field_name}")
    time_axis = "session_date" if "session_date" in frame.columns else "observation_date"
    if time_axis not in frame.columns:
        raise FactorInputError(f"factor_reference_time_axis_is_missing:{role}")
    local = frame.copy()
    local[time_axis] = pd.to_datetime(local[time_axis], errors="raise")
    if local[time_axis].dt.tz is not None:
        local[time_axis] = local[time_axis].dt.tz_localize(None)
    identity_columns = [
        item for item in ("security_sid", "series_key", "listing_sid") if item in local.columns
    ]
    if identity_columns:
        subjects = local[identity_columns[0]].astype(str).unique()
        if len(subjects) != 1:
            raise FactorInputError(f"factor_reference_role_is_not_single_subject:{role}")
    if local.duplicated([time_axis]).any():
        raise FactorInputError(f"factor_reference_role_has_duplicate_dates:{role}")
    if "available_date" in local.columns:
        effective = pd.to_datetime(local["available_date"], errors="raise")
        known = pd.to_datetime(local.get("known_at", local["available_date"]), utc=True)
    else:
        effective = local[time_axis]
        known = pd.to_datetime(local["known_at"], utc=True) if "known_at" in local else None
    mapped_sessions = []
    for value in effective:
        position = calendar_sessions.searchsorted(pd.Timestamp(value), side="left")
        mapped_sessions.append(
            pd.NaT if position >= len(calendar_sessions) else calendar_sessions[position]
        )
    local["_effective_session"] = mapped_sessions
    if known is None:
        local["_known_at"] = calendar_close.reindex(
            pd.DatetimeIndex(local["_effective_session"])
        ).to_numpy()
    else:
        local["_known_at"] = known
    local = local.dropna(subset=["_effective_session"])
    local = local.sort_values("_effective_session", kind="mergesort")
    if local.duplicated(["_effective_session"]).any():
        local = local.groupby("_effective_session", as_index=False, sort=True).last()
    index = pd.MultiIndex.from_product(
        [["global_context"], calendar_sessions], names=["series_key", "session_date"]
    )
    values = pd.Series(
        pd.to_numeric(local[field_name], errors="coerce").to_numpy(),
        index=pd.MultiIndex.from_arrays(
            [["global_context"] * len(local), local["_effective_session"]],
            names=index.names,
        ),
        dtype="float64",
    ).reindex(index)
    availability = pd.Series(
        pd.to_datetime(local["_known_at"], utc=True).to_numpy(),
        index=pd.MultiIndex.from_arrays(
            [["global_context"] * len(local), local["_effective_session"]],
            names=index.names,
        ),
    ).reindex(index)
    # Missingness is observable at native session close, never at midnight.
    fallback = pd.Series(calendar_close.to_numpy(), index=index)
    availability = availability.fillna(fallback)
    return values, availability


def _field_keys(node: ExpressionNode) -> set[str]:
    keys: set[str] = set()
    if node.op == "Field":
        value = node.params.get("field_key")
        if not isinstance(value, str) or not value:
            raise FactorInputError("factor_field_node_has_no_input_key")
        keys.add(value)
    for child in node.args:
        keys.update(_field_keys(child))
    return keys


def _numeric_series(series: pd.Series, *, key: str) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce").astype("float64")
    values.name = key
    return values


def _align_availability_to_output(source: pd.Series, output_index: pd.MultiIndex) -> pd.Series:
    if source.index.equals(output_index):
        return source
    if source.index.names == output_index.names and set(output_index.get_level_values(0)).issubset(
        set(source.index.get_level_values(0))
    ):
        return source.reindex(output_index)
    by_date = source.groupby(level=1, sort=True).max()
    dates = output_index.get_level_values(1)
    return pd.Series(by_date.reindex(dates).to_numpy(), index=output_index)


def _align_validity_to_output(source_valid: pd.Series, output_index: pd.MultiIndex) -> pd.Series:
    if source_valid.index.equals(output_index):
        return source_valid.astype("bool")
    if source_valid.index.names == output_index.names and set(
        output_index.get_level_values(0)
    ).issubset(set(source_valid.index.get_level_values(0))):
        return source_valid.reindex(output_index, fill_value=False).astype("bool")
    by_date = source_valid.groupby(level=1, sort=True).all()
    dates = output_index.get_level_values(1)
    return pd.Series(
        by_date.reindex(dates, fill_value=False).to_numpy(dtype="bool"),
        index=output_index,
    )


def _maximum_availability(
    sources: tuple[pd.Series, ...], *, target_index: pd.MultiIndex
) -> pd.Series:
    if not sources:
        raise FactorInputError("factor_availability_has_no_sources")
    aligned = [
        pd.to_datetime(
            _align_availability_to_output(item, target_index),
            utc=True,
            errors="coerce",
        )
        for item in sources
    ]
    frame = pd.concat(aligned, axis=1)
    result = frame.max(axis=1)
    fallback = pd.Series(
        pd.DatetimeIndex(target_index.get_level_values(1)).tz_localize(UTC),
        index=target_index,
    )
    return result.fillna(fallback)


__all__ = [
    "FactorInputError",
    "FactorInputWorkspace",
    "FactorRuntimeInputs",
    "build_factor_input_workspace",
    "build_factor_runtime_inputs",
    "definition_requires_full_history",
    "definition_current_input_validity",
    "definition_field_keys",
    "factor_runtime_start",
    "maximum_definition_availability",
]
