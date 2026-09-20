"""Factor-owned admission and compilation on the existing session scheduler."""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.framework_inputs import ResolvedFrameworkInputs
from style_rotation.experiment.framework_runtime import prepare_framework_execution
from style_rotation.factor.catalog_queries import validate_catalog_selection
from style_rotation.factor.data_access import CatalogFactorDataService
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.series import factor_dependency_roles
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
    service: FrameworkSessionService, selection: FactorExperimentSelection
) -> FrameworkExperimentSelection:
    """Reuse v0.25 calendar/eligibility calculation only, never its source execution."""
    registry = load_factor_registry()
    catalog = registry.catalog
    if catalog is None:
        raise ValueError("factor_owned_catalog_requires_v026")
    validate_catalog_selection(selection, catalog)
    entries = {e.factor_id: e for e in catalog.entries}
    definitions = {d.definition_id: d for d in registry.definitions}
    active = service.pools.list_active(profile="research_backtest")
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
                pools = [p for p in active if p.universe_key == entry.native_universe_key]
                if len(pools) != 1:
                    raise ValueError(f"factor_native_pool_unavailable:{entry.native_universe_key}")
                channel = pools[0].activation_channel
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
    service: FrameworkSessionService, projection: FrameworkExperimentSelection
) -> tuple[date, date]:
    registry = load_factor_registry()
    definitions = {d.definition_id: d for d in registry.definitions}
    starts, ends = [], []
    for branch in projection.branches:
        for source in branch.signals.sources:
            pool = service.pools.resolve(
                profile="research_backtest", activation_channel=source.activation_channel
            )
            roles = {
                role
                for f in branch.signals.factors
                if f.source_key == source.source_key
                for role in factor_dependency_roles(registry, definitions[f.definition_id])
            }
            for role in roles:
                try:
                    binding = pool.binding(role)
                except LookupError as error:
                    raise ValueError(
                        f"factor_input_dataset_unavailable:{source.activation_channel}:{role}"
                    ) from error
                starts.append(binding.coverage_start)
                ends.append(binding.coverage_end)
    return max(starts), min(ends)


def compile_owned(
    service: FrameworkSessionService, draft: FrameworkDraft, *, actor: str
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
    window, pools, days = service._resolve_window(draft)
    data = data_service(service)
    # Admission resolves every fixed dependency before compiling. The resulting context
    # receipts are retained alongside the materialized scores used by the scheduler.
    ids = tuple(sorted({f.factor_id for b in selection.branches for f in b.signals.factors}))
    factor_plan = data.resolve(
        ids,
        investment=selection.investment,
        start=window.input_history_start,
        end=window.result_end_session,
    )
    prepared = service.lane.submit(
        prepare_framework_execution,
        selection,
        window=window,
        resolver=service.resolver,
        contexts=service.contexts,
        factors=service.factors,
        signals=service.signals,
        owned_data=data,
        maximum_signal_age=timedelta(days=draft.maximum_signal_age_days),
    ).result()
    gaps = cross_sectional_coverage_gaps(selection, prepared.investment, prepared.scores)
    if gaps:
        valid = [d for d in days if d > gaps[-1]]
        if draft.start is not None or len(valid) < 2:
            raise ValueError(f"framework_signal_coverage_incomplete_at_end:{gaps[-1]}")
        return compile_owned(service, draft.model_copy(update={"start": valid[0]}), actor=actor)
    for group in factor_plan.groups:
        current = service.pools.resolve(
            profile="research_backtest", activation_channel=group.context.activation_channel
        )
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
        )
    return compiled
