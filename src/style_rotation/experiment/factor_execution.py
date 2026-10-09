"""Factor-owned inputs for the shared model and strategy execution pipeline."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING, cast

import numpy as np
import pandas as pd

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolProfile
from style_rotation.experiment.framework_inputs import (
    FrameworkInputResolver,
    FrameworkInputSnapshot,
)
from style_rotation.experiment.run_context import ResolvedRunWindow, RunContextService
from style_rotation.factor.catalog_queries import validate_catalog_selection
from style_rotation.factor.data_access import CatalogFactorDataService, FactorDataPlan
from style_rotation.factor.feature_packs import AssetType
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.model.runtime import (
    ModelRunRequest,
    ModelRuntimeResult,
    aggregate_deterministic_features,
    run_aligned_supervised_model,
    validate_model_request,
)
from style_rotation.signal.alignment import align_signal_to_decisions
from style_rotation.signal.materialization import SignalMaterializationService, load_signal_rows
from style_rotation.signal.views import SignalViewCompileRequest, compile_signal_view
from style_rotation.strategy.framework_runtime import (
    daily_decision_calendar,
    eligible_subjects_on_session,
)

if TYPE_CHECKING:
    from style_rotation.experiment.framework_runtime import PreparedFrameworkExecution


def prepare_factor_execution(
    selection: FactorExperimentSelection,
    *,
    window: ResolvedRunWindow,
    resolver: FrameworkInputResolver,
    contexts: RunContextService,
    data: CatalogFactorDataService,
    signals: SignalMaterializationService,
    maximum_signal_age: timedelta,
    profile: AssetPoolProfile = "research_backtest",
    pinned_plan: FactorDataPlan | None = None,
    input_snapshot: FrameworkInputSnapshot | None = None,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> PreparedFrameworkExecution:
    from style_rotation.experiment.framework_runtime import (
        PreparedFrameworkExecution,
        factor_ready_subjects,
    )

    validate_catalog_selection(selection, data.catalog)
    entries = {e.factor_id: e for e in data.catalog.entries}
    definitions = {d.definition_id: d for d in load_factor_registry().definitions}
    dimensions_by_branch: dict[str, tuple[str, ...]] = {}
    # Validate training/output combinations before data reads or materialization.
    for branch in selection.branches:
        choice = branch.signals.model
        if choice.parameter_preset_key is not None:
            raise ValueError("model_parameter_override_not_supported_by_runtime")
        if (
            branch.framework == "timing"
            and current_research_method_registry().model(choice.family_key).execution_mode
            == "supervised"
        ):
            raise ValueError("supervised_portfolio_target_requires_declared_label_adapter")
        selected_entries = {f.signal_key: entries[f.factor_id] for f in branch.signals.factors}
        dimensions_by_branch[branch.framework] = (
            (
                branch.signals.model_dimension_keys
                or tuple(selected_entries[key].category for key in choice.ordered_signal_keys)
            )
            if choice.family_key == "hierarchical_weighted_mean"
            else ()
        )
        validate_model_request(
            ModelRunRequest(
                "admission",
                choice.family_key,
                choice.ordered_signal_keys,
                choice.target_key,
                choice.training_preset_key,
                dimensions_by_branch[branch.framework],
            )
        )
    if on_progress:
        on_progress("resolve_inputs", 0, 1)
    context = resolver.resolve_investment(
        selection.investment,
        window=window,
        profile=profile,
        **({"snapshot": input_snapshot} if input_snapshot is not None else {}),
    )
    investment = getattr(contexts, "defer_required_inputs", contexts.load_required_inputs)(context)
    calendar = daily_decision_calendar(investment)
    plan = pinned_plan or data.resolve(
        tuple(sorted({f.factor_id for b in selection.branches for f in b.signals.factors})),
        investment=selection.investment,
        start=window.input_history_start,
        end=window.result_end_session,
        investment_pool_revision_id=context.asset_pool_revision_id,
        profile=profile,
    )
    if pinned_plan is not None:
        from style_rotation.experiment.signal_dates import factor_signal_ends
        signal_ends = factor_signal_ends(selection, window.result_end_session, context.market_keys[0]) if input_snapshot is not None and input_snapshot.unified_inputs else {}
        def required_end(group):
            return max(signal_ends.get(e.factor_id, window.result_end_session) for e in group.entries)
        requested_ids = {f.factor_id for b in selection.branches for f in b.signals.factors}
        if {e.factor_id for g in plan.groups for e in g.entries} != requested_ids or any(
            g.context.profile != profile
            or g.request.materialization_start != window.input_history_start
            or g.request.materialization_end != required_end(g)
            or g.context.window.input_history_start > window.input_history_start
            or g.context.window.requested_end != required_end(g)
            for g in plan.groups
        ):
            raise ValueError("factor_pinned_plan_scope_differs")
    if on_progress:
        on_progress("materialize_signals", 0, 1)
    factors = {r.entry.factor_id: r for r in data.materialize(plan)}
    # A signal is transformed on its native calendar, before market-to-asset broadcast.
    aligned_memo: dict[str, pd.DataFrame] = {}
    scores: dict[str, pd.DataFrame] = {}
    trained: dict[str, ModelRuntimeResult] = {}
    branch_identities = []
    cutoffs = calendar.set_index("decision_id").cutoff_at
    grid = pd.DataFrame(
        [
            (day, sid)
            for day in calendar.decision_id
            for sid in sorted(eligible_subjects_on_session(investment, day))
        ],
        columns=["decision_id", "security_sid"],
    )
    if grid.empty:
        raise ValueError("factor_model_investment_population_empty")
    for branch in sorted(selection.branches, key=lambda b: b.framework):
        chosen = {f.signal_key: f for f in branch.signals.factors}
        choice = branch.signals.model
        frames, ids = [], []
        scalar = branch.signals.output == "market_scalar"
        axis = calendar[["decision_id"]] if scalar else grid
        for key in choice.ordered_signal_keys:
            selected = chosen[key]
            factor = factors[selected.factor_id]
            native = factor.materialization.context
            definition = definitions[factor.entry.formula_definition_id]
            families = (
                set(native.instrument_families)
                if native.unified_investment is not None
                else {
                    s.instrument_family
                    for s in native.security_asset_states
                    if s.population_available
                }
            )
            if len(families) != 1 or not families <= {"stock", "etf"}:
                raise ValueError("factor_signal_instrument_type_not_supported")
            view = compile_signal_view(
                SignalViewCompileRequest(
                    definition_id=definition.definition_id,
                    asset_type=cast(AssetType, next(iter(families))),
                    asset_context_fingerprint=native.signal_asset_context_fingerprint,
                    transforms=selected.transforms,
                    broadcast_context=definition.entity_axis != "security_panel",
                )
            )
            identity = sha256_hexdigest(
                {"factor": factor.fingerprint, "view": view.signal_fingerprint}
            )
            ids.append("owned_signal." + identity)
            market = factor.entry.output == "market_series"
            subjects: tuple[str, ...]
            if identity not in aligned_memo:
                result = signals.materialize(factor.materialization, signal_views=(view,))
                rows = load_signal_rows(
                    result,
                    axis=(
                        "security_panel"
                        if definition.entity_axis == "security_panel"
                        else "global_context"
                    ),
                )
                if market:
                    if "security_sid" in rows and rows.security_sid.nunique() != 1:
                        raise ValueError("fixed_market_preset_requires_single_security")
                    rows = rows.assign(security_sid=factor.entry.factor_id)
                    subjects = (factor.entry.factor_id,)
                else:
                    subjects = tuple(str(s) for s in context.available_security_sids)
                aligned = align_signal_to_decisions(
                    rows,
                    calendar,
                    subject_sids=subjects,
                    maximum_age=maximum_signal_age,
                )
                aligned_memo[identity] = aligned.drop(columns="security_sid") if market else aligned
            aligned = aligned_memo[identity]
            keys = ["decision_id"] if market else ["decision_id", "security_sid"]
            frames.append(
                axis.merge(
                    aligned,
                    on=keys,
                    how="left",
                    validate="many_to_one" if market else "one_to_one",
                )
            )
        dimensions = dimensions_by_branch[branch.framework]
        document = {
            "selection": branch.model_dump(mode="json"),
            "signals": ids,
            "dimension_keys": dimensions,
            "dimension_policy": branch.signals.dimension_policy,
            "investment": context.run_context_id,
            "maximum_age_seconds": maximum_signal_age.total_seconds(),
        }
        fingerprint = sha256_hexdigest(document)
        branch_identities.append(fingerprint)
        request = ModelRunRequest(
            "model." + fingerprint[:24],
            choice.family_key,
            tuple(ids),
            choice.target_key,
            choice.training_preset_key,
            dimensions,
        )
        validate_model_request(request)
        matrix = np.column_stack([f.value.to_numpy(dtype=float) for f in frames])
        frame = axis.copy()
        known = pd.concat([f.known_at.reset_index(drop=True) for f in frames], axis=1).max(axis=1)
        frame["known_at"] = known.where(known.notna(), frame.decision_id.map(cutoffs))
        if scalar:
            frame["security_sid"] = "portfolio"
        ready = np.column_stack(
            [
                ~f.missing_reason.isin(
                    ["insufficient_history", "source_not_yet_available"]
                ).to_numpy()
                for f in frames
            ]
        ).all(axis=1)
        if branch.framework == "cross_sectional":
            asset_history = max(
                definitions[
                    entries[f.factor_id].formula_definition_id
                ].history.input_history_sessions
                for f in branch.signals.factors
                if entries[f.factor_id].output == "analysis_assets"
            )
            eligible_ready = factor_ready_subjects(
                investment, list(calendar.decision_id), asset_history
            )
            ready &= np.array(
                [
                    sid in eligible_ready[day]
                    for day, sid in zip(axis.decision_id, axis.security_sid, strict=True)
                ]
            )
        if on_progress:
            on_progress("model_scores", 0, 1)
        if (
            current_research_method_registry().model(choice.family_key).execution_mode
            == "supervised"
        ):
            for i, signal_id in enumerate(ids):
                frame[signal_id] = matrix[:, i]
            result_model = run_aligned_supervised_model(
                investment,
                request,
                frame,
                reuse_cache=getattr(contexts, "model_cache", None),
                input_fingerprint=fingerprint,
            )
            trained[branch.framework] = result_model
            readiness = axis.assign(factor_history_ready=ready)
            frame = result_model.scores.rename(columns={"session_date": "decision_id"}).copy()
            frame["decision_id"] = pd.to_datetime(frame.decision_id).dt.date
            frame["known_at"] = pd.to_datetime(frame.known_at, utc=True)
            frame = frame[["decision_id", "security_sid", "score", "known_at"]].merge(
                readiness,
                on=["decision_id", "security_sid"],
                validate="one_to_one",
            )
        else:
            frame["score"] = aggregate_deterministic_features(matrix, request)
            if branch.framework == "cross_sectional":
                frame["factor_history_ready"] = ready
        if branch.signals.output == "equal_weight_analysis_assets":
            frame = pd.DataFrame(
                [
                    {
                        "decision_id": day,
                        "security_sid": "portfolio",
                        "score": float(g.score.mean())
                        if len(g) and g.score.notna().all()
                        else np.nan,
                        "known_at": g.known_at.max() if len(g) else cutoffs[day],
                    }
                    for day in calendar.decision_id
                    for g in [frame.loc[frame.decision_id == day]]
                ]
            )
        scores[branch.framework] = frame
    return PreparedFrameworkExecution(
        investment,
        scores,
        sha256_hexdigest(
            {
                "schema": (
                    "factor_execution.v2_price_history"
                    if getattr(investment.context, "unified_investment", None) is not None
                    else "factor_execution.v1"
                ),
                "branches": branch_identities,
            }
        ),
        trained,
        tuple(group.context for group in plan.groups),
    )
