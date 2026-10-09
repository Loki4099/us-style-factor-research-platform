"""Factor-owned admission and compilation on the existing session scheduler."""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolProfile
from style_rotation.data.manual_selection import DURABLE_TERMINAL_DATE
from style_rotation.experiment.framework_inputs import (
    FrameworkInputSnapshot,
    ResolvedFrameworkInputs,
)
from style_rotation.experiment.framework_runtime import prepare_framework_execution
from style_rotation.factor.catalog_queries import validate_catalog_selection
from style_rotation.factor.data_access import CatalogFactorDataService, native_pool_channel
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.series import factor_dependency_roles
from style_rotation.runtime.task_policy import submit_measured
from style_rotation.strategy.framework_runtime import cross_sectional_coverage_gaps

if TYPE_CHECKING:
    from style_rotation.experiment.framework_session import (
        FrameworkCompiled,
        FrameworkDraft,
        FrameworkSessionService,
    )


def data_service(service: FrameworkSessionService) -> CatalogFactorDataService:
    return CatalogFactorDataService(
        service.pools, service.contexts, service.factors, data_root=service.data_root
    )


def window_projection(
    service: FrameworkSessionService,
    selection: FactorExperimentSelection,
    *,
    profile: AssetPoolProfile = "research_backtest",
) -> FrameworkExperimentSelection:
    """Reuse v0.25 calendar/eligibility calculation only, never its source execution."""
    registry = load_factor_registry()
    catalog = registry.catalog
    if catalog is None:
        raise ValueError("factor_owned_catalog_requires_v026")
    validate_catalog_selection(selection, catalog)
    entries = {e.factor_id: e for e in catalog.entries}
    definitions = {d.definition_id: d for d in registry.definitions}
    document = selection.model_dump(mode="json")
    document["schema_version"] = "v0.25.framework_experiment.v1"
    for branch in document["branches"]:
        chain = branch["signals"]
        sources = []
        for factor in chain["factors"]:
            entry = entries[factor.pop("factor_id")]
            factor["definition_id"] = entry.formula_definition_id
            factor["source_key"] = factor["signal_key"]
            channel = selection.investment.activation_channel
            subjects = selection.investment.selection.model_dump(mode="json")
            if entry.native_universe_key:
                channel = native_pool_channel(service.pools, entry.native_universe_key, profile)
                fixed = {i.subject_key for i in entry.inputs if i.binding == "fixed_security"}
                # Context factors use native market population; fixed presets use one asset.
                subjects = (
                    {"mode": "subset", "subject_keys": sorted(fixed)}
                    if definitions[entry.formula_definition_id].entity_axis == "security_panel"
                    else {"mode": "all_pool", "subject_keys": []}
                )
            sources.append(
                dict(
                    source_key=factor["source_key"],
                    source_kind="ohlcv",
                    activation_channel=channel,
                    dataset_role="valuation_market",
                    selection=subjects,
                )
            )
        chain["sources"] = sources
        chain.pop("model_dimension_keys", None)
        chain.pop("dimension_policy", None)
        chain["output"] = (
            dict(axis="investment_security", method="same_security_identity")
            if branch["framework"] == "cross_sectional"
            else dict(axis="portfolio_scalar", method="equal_weight_subject_mean")
        )
    return FrameworkExperimentSelection.model_validate(document)


def dependency_coverage(
    service: FrameworkSessionService,
    projection: FrameworkExperimentSelection,
    *,
    profile: AssetPoolProfile = "research_backtest",
    snapshot: FrameworkInputSnapshot | None = None,
    unified: bool = False,
) -> tuple[date, date]:
    registry = load_factor_registry()
    definitions = {d.definition_id: d for d in registry.definitions}
    starts, ends = [], []
    for branch in projection.branches:
        for source in branch.signals.sources:
            pool = (
                snapshot.pool(source.activation_channel, profile)
                if snapshot is not None
                else service.pools.resolve(
                    profile=profile, activation_channel=source.activation_channel
                )
            )
            roles = {
                role
                for f in branch.signals.factors
                if f.source_key == source.source_key
                for role in factor_dependency_roles(registry, definitions[f.definition_id])
            }
            for role in roles:
                if unified and role == "valuation_market":
                    # Asset histories, not the compatibility envelope, own this coverage.
                    continue
                try:
                    binding = pool.binding(role)
                except LookupError as error:
                    raise ValueError(
                        f"factor_input_dataset_unavailable:{source.activation_channel}:{role}"
                    ) from error
                starts.append(binding.coverage_start)
                covered = binding.coverage_end
                if unified and role == "implied_volatility":
                    from style_rotation.experiment.catalog_scope import catalog_runtime_metadata
                    from style_rotation.experiment.signal_dates import reference_valuation_end

                    catalogs = (
                        [
                            item.assets
                            for _, item in snapshot.catalogs
                            if item.activation_channel == source.activation_channel
                        ]
                        if snapshot
                        else []
                    )
                    scope = (
                        catalog_runtime_metadata(
                            catalogs[0].identities, universe_key=pool.universe_key
                        )[0]
                        if catalogs
                        else pool.runtime_scope()
                    )
                    if len(scope.market_keys) != 1:
                        raise ValueError("reference_calendar_market_ambiguous")
                    market = scope.market_keys[0]
                    covered = reference_valuation_end(
                        covered, pool.binding("calendar").coverage_end, market, branch.frequencies
                    )
                ends.append(covered)
    return max(starts, default=date.min), min(ends, default=date.max)


def compile_owned(
    service: FrameworkSessionService, draft: FrameworkDraft, *, actor: str, unified: bool = False
) -> FrameworkCompiled:
    from style_rotation.experiment.framework_session import FrameworkCompiled, _Plan

    assert isinstance(draft.selection, FactorExperimentSelection)
    selection = draft.selection
    catalog = load_factor_registry().catalog
    if catalog is None:
        raise ValueError("factor_owned_catalog_requires_v026")
    entries = {e.factor_id: e for e in catalog.entries}
    validate_catalog_selection(selection, catalog)
    document = selection.model_dump(mode="json")
    for branch in document["branches"]:
        chain = branch["signals"]
        if (
            chain["model"]["family_key"] == "hierarchical_weighted_mean"
            and not chain["model_dimension_keys"]
        ):
            selected = {f["signal_key"]: entries[f["factor_id"]] for f in chain["factors"]}
            chain["model_dimension_keys"] = [
                selected[key].category for key in chain["model"]["ordered_signal_keys"]
            ]
    selection = FactorExperimentSelection.model_validate(document)
    draft = draft.model_copy(update={"selection": selection})
    snapshot = None
    if unified:
        from style_rotation.experiment.framework_snapshot import (
            build_framework_snapshot,
        )

        projected = draft.model_copy(update={"selection": window_projection(service, selection)})
        snapshot, (window, pools, days) = build_framework_snapshot(
            service, projected, with_window=True
        )
    else:
        window, pools, days = service._resolve_window(draft)
    data = data_service(service)
    # Admission resolves every fixed dependency before compiling. The resulting context
    # receipts are retained alongside the materialized scores used by the scheduler.
    ids = tuple(sorted({f.factor_id for b in selection.branches for f in b.signals.factors}))
    signal_ends = None
    if unified:
        from style_rotation.experiment.catalog_scope import catalog_runtime_metadata
        from style_rotation.experiment.signal_dates import factor_signal_ends

        catalog = snapshot.catalog("investment")
        market_scope = (
            catalog_runtime_metadata(
                catalog.identities,
                universe_key=pools[selection.investment.activation_channel].universe_key,
            )[0]
            if catalog is not None
            else pools[selection.investment.activation_channel].runtime_scope()
        )
        signal_ends = factor_signal_ends(
            selection, window.result_end_session, market_scope.market_keys[0]
        )
    factor_plan = data.resolve(
        ids,
        investment=selection.investment,
        start=window.input_history_start,
        end=window.result_end_session,
        pinned_pools=pools,
        **({"unified_snapshot": snapshot} if snapshot is not None else {}),
        investment_pool_revision_id=pools[
            selection.investment.activation_channel
        ].asset_pool_revision_id,
        required_through=signal_ends,
    )
    # The admission key is known before score/model preparation. Reuse only an
    # actor-owned live plan with the exact immutable dependencies and window.
    from style_rotation.experiment.evidence_identity import evidence_digest
    admission_key = sha256_hexdigest(dict(
        draft=draft.model_dump(mode="json"), factors=factor_plan.fingerprint,
        window=window.identity_document(),
        investment=evidence_digest(snapshot.unified_inputs) if snapshot is not None else None,
        catalogs=tuple((k, v.activation_channel, v.selection.model_dump(mode="json"),
                        evidence_digest(v.assets)) for k, v in snapshot.catalogs) if snapshot is not None else None,
        pools=tuple((p.activation_channel, p.asset_pool_revision_id) for p in pools.values()),
        terminal=DURABLE_TERMINAL_DATE.get(),
    ))
    with service.lock:
        reusable = next((p for p in service.plans.values()
            if p.owner == actor and p.owned_admission_key == admission_key), None)
    if reusable is not None:
        if unified:
            for context in (reusable.resolved.investment, *reusable.owned_contexts):
                service.contexts.require_current_unified_inputs(context)
        from style_rotation.runtime.task_policy import require_current
        require_current()
        with service.lock:
            if any(p is reusable for p in service.plans.values()):
                return reusable.compiled
    prepared = submit_measured(
        service.lane,
        prepare_framework_execution,
        selection,
        window=window,
        resolver=service.resolver,
        contexts=service.contexts,
        factors=service.factors,
        signals=service.signals,
        owned_data=data,
        owned_plan=factor_plan,
        input_snapshot=(
            snapshot.for_inputs(("investment",))
            if snapshot is not None
            else FrameworkInputSnapshot(tuple(pools.values()))
        ),
        maximum_signal_age=timedelta(days=draft.maximum_signal_age_days),
    ).result()
    gaps = cross_sectional_coverage_gaps(selection, prepared.investment, prepared.scores)
    if DURABLE_TERMINAL_DATE.get() is not None:
        gaps = tuple(d for d in gaps if d < DURABLE_TERMINAL_DATE.get())
    if gaps:
        valid = [d for d in days if d > gaps[-1]]
        if draft.start is not None or len(valid) < 2:
            raise ValueError(f"framework_signal_coverage_incomplete_at_end:{gaps[-1]}")
        return compile_owned(
            service, draft.model_copy(update={"start": valid[0]}), actor=actor, unified=unified
        )
    for group in factor_plan.groups:
        current = pools[group.context.activation_channel]
        if current.asset_pool_revision_id != group.context.asset_pool_revision_id:
            raise ValueError("framework_source_changed_during_compile")
    investment = prepared.investment.context
    if (
        investment.asset_pool_revision_id
        != pools[selection.investment.activation_channel].asset_pool_revision_id
    ):
        raise ValueError("framework_investment_changed_during_compile")
    fingerprint = sha256_hexdigest(
        {
            "draft": draft.model_dump(mode="json"),
            "prepared": prepared.identity,
            "factors": factor_plan.fingerprint,
        }
    )
    compiled = FrameworkCompiled(
        compiled_id=uuid4(),
        fingerprint=fingerprint,
        start=window.first_decision_session,
        end=window.result_end_session,
        history_start=window.input_history_start,
        branch_count=len(selection.frequency_pairs()) * 2,
        selection=selection,
    )
    with service.lock:
        for plan in service.plans.values():
            if plan.owner == actor and plan.compiled.fingerprint == fingerprint:
                return plan.compiled
        if len(service.plans) >= 64:
            raise ValueError("framework_session_capacity_release_finished_tasks")
        service.plans[compiled.compiled_id] = _Plan(
            actor,
            draft.model_copy(deep=True),
            compiled,
            window,
            ResolvedFrameworkInputs(investment, (), prepared.identity),
            fingerprint,
            prepared,
            tuple(g.context for g in factor_plan.groups),
            owned_admission_key=admission_key,
        )
    return compiled
