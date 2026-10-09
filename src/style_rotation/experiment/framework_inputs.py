"""Resolve explicit framework inputs through the existing data and factor services."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol, cast
from uuid import UUID

import pandas as pd

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.catalog.strategy_framework import (
    FrameworkExperimentSelection,
    InvestmentSelection,
    MappedOutput,
    ScalarOutput,
    StrategyBranch,
    SubjectSelection,
    validate_output_subjects,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolProfile, ResolvedAssetPool
from style_rotation.data.asset_selection import ResolvedAssetSelection
from style_rotation.experiment.run_context import (
    ResolvedRunContext,
    ResolvedRunWindow,
    RunContextRequest,
    RunContextService,
)
from style_rotation.experiment.unified_eligibility import ResolvedInvestmentEligibility
from style_rotation.factor.documentation import research_taxonomy
from style_rotation.factor.feature_packs import AssetType
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationResult,
    FactorMaterializationService,
)
from style_rotation.factor.series import factor_dependency_roles
from style_rotation.model.runtime import ModelRunRequest, validate_model_request
from style_rotation.signal.alignment import align_signal_to_decisions
from style_rotation.signal.materialization import (
    SignalMaterializationResult,
    SignalMaterializationService,
    load_signal_rows,
)
from style_rotation.signal.views import (
    CompiledSignalView,
    SignalViewCompileRequest,
    compile_signal_view,
)


class FrameworkInputError(ValueError):
    pass


class PoolResolver(Protocol):
    def resolve(
        self,
        *,
        profile: AssetPoolProfile,
        activation_channel: str,
        asset_pool_revision_id: UUID | None = None,
    ) -> ResolvedAssetPool: ...


@dataclass(frozen=True)
class FrameworkCatalogInput:
    activation_channel: str
    selection: SubjectSelection
    assets: ResolvedAssetSelection


@dataclass(frozen=True)
class FrameworkInputSnapshot:
    """Request-owned immutable evidence, shared by window and context resolution."""

    pools: tuple[ResolvedAssetPool, ...]
    unified_inputs: tuple[tuple[str, ResolvedInvestmentEligibility], ...] = ()
    known_at: datetime | None = None
    catalogs: tuple[tuple[str, FrameworkCatalogInput], ...] = ()

    def __post_init__(self):
        channels = [p.activation_channel for p in self.pools]
        if len(channels) != len(set(channels)):
            raise FrameworkInputError("snapshot_duplicate_channel")
        keys = [key for key, _ in self.unified_inputs]
        if len(keys) != len(set(keys)):
            raise FrameworkInputError("snapshot_duplicate_input")
        if self.unified_inputs and (self.known_at is None or self.known_at.utcoffset() is None):
            raise FrameworkInputError("snapshot_unified_knowledge_cutoff_required")

    def catalog(self, key):
        item = dict(self.catalogs).get(key)
        return item.assets if item is not None else None

    def catalog_for(self, channel, selection):
        found = [
            i.assets
            for _, i in self.catalogs
            if i.activation_channel == channel and i.selection == selection
        ]
        if not found or any(i != found[0] for i in found[1:]):
            raise FrameworkInputError("snapshot_catalog_source_missing_or_conflicting")
        return found[0]

    def for_inputs(self, keys):
        self.require_inputs(tuple(k for k, _ in self.unified_inputs))
        wanted = set(keys)
        if not wanted <= {k for k, _ in self.unified_inputs}:
            raise FrameworkInputError("snapshot_unified_input_scope_differs")
        return FrameworkInputSnapshot(
            self.pools,
            tuple((k, v) for k, v in self.unified_inputs if k in wanted),
            self.known_at,
            tuple((k, v) for k, v in self.catalogs if k in wanted),
        )

    def pool(self, channel, profile):
        found = next((p for p in self.pools if p.activation_channel == channel), None)
        if found is None or found.profile != profile:
            raise FrameworkInputError("snapshot_pool_scope_missing_or_mismatched")
        return found

    def require_inputs(self, keys):
        if self.catalogs and (
            {k for k, _ in self.catalogs} != set(keys) or len(self.catalogs) != len(set(keys))
        ):
            raise FrameworkInputError("snapshot_catalog_input_scope_differs")
        if self.unified_inputs and {key for key, _ in self.unified_inputs} != set(keys):
            raise FrameworkInputError("snapshot_unified_input_scope_differs")

    def investment(self, key):
        return dict(self.unified_inputs).get(key)


@dataclass(frozen=True)
class ResolvedSourceInput:
    source_key: str
    context: ResolvedRunContext
    subject_keys: tuple[str, ...]
    factor_request: FactorMaterializationRequest
    signal_views: tuple[CompiledSignalView, ...]
    signal_bindings: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ResolvedBranchInput:
    framework: str
    sources: tuple[ResolvedSourceInput, ...]
    model_request: ModelRunRequest
    # Training labels always belong to the declared investment object, not a source pool.
    target_context: ResolvedRunContext
    fingerprint: str


@dataclass(frozen=True)
class ResolvedFrameworkInputs:
    investment: ResolvedRunContext
    branches: tuple[ResolvedBranchInput, ...]
    fingerprint: str


@dataclass(frozen=True)
class MaterializedSourceInput:
    framework: str
    source_key: str
    factors: FactorMaterializationResult
    signals: SignalMaterializationResult


class FrameworkInputResolver:
    def __init__(self, pools: PoolResolver, contexts: RunContextService) -> None:
        self._pools = pools
        self._contexts = contexts

    def resolve_investment(
        self,
        selection: InvestmentSelection,
        *,
        window: ResolvedRunWindow,
        profile: AssetPoolProfile = "research_backtest",
        snapshot: FrameworkInputSnapshot | None = None,
    ) -> ResolvedRunContext:
        if snapshot is not None:
            snapshot.require_inputs(("investment",))
        pool = (
            snapshot.pool(selection.activation_channel, profile)
            if snapshot is not None
            else self._pools.resolve(
                profile=profile, activation_channel=selection.activation_channel
            )
        )
        if pool.profile != profile or pool.activation_channel != selection.activation_channel:
            raise FrameworkInputError("investment_resolution_scope_mismatch")
        _, sids = _subjects(
            pool, selection.selection, snapshot.catalog("investment") if snapshot else None
        )
        return self._context(
            pool, selection.selection, sids, window, (), snapshot=snapshot, input_key="investment"
        )

    def resolve(
        self,
        selection: FrameworkExperimentSelection,
        *,
        window: ResolvedRunWindow,
        profile: AssetPoolProfile = "research_backtest",
        snapshot: FrameworkInputSnapshot | None = None,
    ) -> ResolvedFrameworkInputs:
        # Request-local pinning: another request sees a newly published head; one request cannot
        # mix generations if the investment and several sources name the same activation channel.
        pinned: dict[str, ResolvedAssetPool] = {}
        if snapshot is not None:
            snapshot.require_inputs(
                (
                    "investment",
                    *(
                        f"{b.framework}:{s.source_key}"
                        for b in selection.branches
                        for s in b.signals.sources
                    ),
                )
            )

        def pool_for(channel: str) -> ResolvedAssetPool:
            if channel not in pinned:
                pool = (
                    snapshot.pool(channel, profile)
                    if snapshot is not None
                    else self._pools.resolve(profile=profile, activation_channel=channel)
                )
                if pool.profile != profile or pool.activation_channel != channel:
                    raise FrameworkInputError("source_resolution_scope_mismatch")
                pinned[channel] = pool
            return pinned[channel]

        investment_pool = pool_for(selection.investment.activation_channel)
        investment_keys, investment_sids = _subjects(
            investment_pool,
            selection.investment.selection,
            snapshot.catalog("investment") if snapshot else None,
        )
        investment = self._context(
            investment_pool,
            selection.investment.selection,
            investment_sids,
            window,
            (),
            snapshot=snapshot,
            input_key="investment",
        )
        branches: list[ResolvedBranchInput] = []
        registry = load_factor_registry()
        definitions = {d.definition_id: d for d in registry.definitions}
        for branch in sorted(selection.branches, key=lambda b: b.framework):
            sources: list[ResolvedSourceInput] = []
            signal_ids: dict[str, str] = {}
            source_subjects: list[frozenset[str]] = []
            for source in sorted(branch.signals.sources, key=lambda s: s.source_key):
                pool = pool_for(source.activation_channel)
                # The present OHLCV adapter supplies formula-visible valuation coordinates.
                # Do not reinterpret a Dataset key or a benchmark role as a requested role.
                if source.dataset_role != "valuation_market":
                    raise FrameworkInputError("ohlcv_source_requires_valuation_market_role")
                binding = pool.binding(source.dataset_role)
                if binding.dataset_key != "market_daily_bar":
                    raise FrameworkInputError("ohlcv_source_dataset_type_mismatch")
                catalog = (
                    snapshot.catalog(f"{branch.framework}:{source.source_key}")
                    if snapshot
                    else None
                )
                keys, sids = _subjects(pool, source.selection, catalog)
                source_subjects.append(frozenset(keys))
                if catalog is not None:
                    from style_rotation.experiment.catalog_scope import catalog_runtime_metadata

                    scope, _ = catalog_runtime_metadata(
                        catalog.identities, universe_key=pool.universe_key
                    )
                else:
                    scope = pool.runtime_scope(visible_security_sids=frozenset(sids))
                if len(scope.instrument_families) != 1 or scope.instrument_families[0] not in (
                    "stock",
                    "etf",
                ):
                    raise FrameworkInputError("source_instrument_type_not_supported")
                chosen = tuple(
                    f for f in branch.signals.factors if f.source_key == source.source_key
                )
                definition_ids = tuple(sorted({f.definition_id for f in chosen}))
                roles: set[str] = set()
                for definition_id in definition_ids:
                    definition = definitions.get(definition_id)
                    if definition is None:
                        raise FrameworkInputError(f"unknown_factor:{definition_id}")
                    if definition.raw_expression.axis != "security_panel":
                        raise FrameworkInputError("source_factor_requires_explicit_security_panel")
                    dependencies = set(factor_dependency_roles(registry, definition))
                    if not dependencies <= {"calendar", source.dataset_role}:
                        raise FrameworkInputError("factor_has_undeclared_source_dependencies")
                    roles.update(dependencies)
                context = self._context(
                    pool,
                    source.selection,
                    sids,
                    window,
                    tuple(sorted(roles)),
                    snapshot=snapshot,
                    input_key=f"{branch.framework}:{source.source_key}",
                )
                views = tuple(
                    compile_signal_view(
                        SignalViewCompileRequest(
                            definition_id=f.definition_id,
                            asset_type=cast(AssetType, scope.instrument_families[0]),
                            asset_context_fingerprint=context.signal_asset_context_fingerprint,
                            transforms=f.transforms,
                        )
                    )
                    for f in chosen
                )
                bindings = tuple(
                    (f.signal_key, v.signal_view_id) for f, v in zip(chosen, views, strict=True)
                )
                signal_ids.update(bindings)
                sources.append(
                    ResolvedSourceInput(
                        source.source_key,
                        context,
                        keys,
                        FactorMaterializationRequest(definition_ids),
                        tuple({v.signal_view_id: v for v in views}.values()),
                        bindings,
                    )
                )
            # Existing aggregators align security-panel columns by identity. An intersection would
            # silently drop members; heterogeneous subjects require a separately declared adapter.
            if any(keys != source_subjects[0] for keys in source_subjects[1:]):
                raise FrameworkInputError("model_sources_require_explicit_subject_alignment")
            output = branch.signals.output
            if isinstance(output, MappedOutput) and not {
                m.investment_security_key for m in output.mappings
            } <= set(investment_keys):
                raise FrameworkInputError("mapping_target_outside_investment_selection")
            validate_output_subjects(
                output,
                scored_subject_keys=source_subjects[0],
                eligible_investment_keys=frozenset(investment_keys),
            )
            model = _model_request(branch, signal_ids)
            identity = {
                "framework": branch.framework,
                "sources": [
                    {"context": s.context.run_context_id, "signals": s.signal_bindings}
                    for s in sources
                ],
                "model": model,
                "output": output.model_dump(mode="json"),
                "investment_context": investment.run_context_id,
            }
            branches.append(
                ResolvedBranchInput(
                    branch.framework, tuple(sources), model, investment, sha256_hexdigest(identity)
                )
            )
        return ResolvedFrameworkInputs(
            investment,
            tuple(branches),
            sha256_hexdigest(
                {
                    "investment": investment.run_context_id,
                    "branches": [(b.framework, b.fingerprint) for b in branches],
                }
            ),
        )

    def _context(
        self,
        pool: ResolvedAssetPool,
        selection: SubjectSelection,
        sids: tuple[UUID, ...],
        window: ResolvedRunWindow,
        factor_roles: tuple[str, ...],
        *,
        snapshot: FrameworkInputSnapshot | None = None,
        input_key: str = "investment",
    ) -> ResolvedRunContext:
        request = RunContextRequest(
            profile=pool.profile,
            activation_channel=pool.activation_channel,
            asset_pool_revision_id=pool.asset_pool_revision_id,
            asset_selection_mode=selection.mode,
            selected_security_sids=sids if selection.mode == "subset" else (),
            window=window,
            factor_dataset_ids=(),
            history_dataset_roles=tuple(sorted({"calendar", "valuation_market", *factor_roles})),
            result_dataset_roles=("benchmark_market", "calendar", "valuation_market"),
        )
        if snapshot is not None and snapshot.catalogs:
            item = dict(snapshot.catalogs).get(input_key)
            if (
                item is None
                or item.activation_channel != pool.activation_channel
                or item.selection != selection
            ):
                raise FrameworkInputError("snapshot_catalog_source_differs")
        investment = snapshot.investment(input_key) if snapshot is not None else None
        if investment is None:
            return self._contexts.resolve(request)
        if set(investment.qualification.selection.security_sids) != set(sids):
            raise FrameworkInputError("unified_catalog_selection_scope_differs")
        return self._contexts.resolve_qualified_unified(
            request,
            investment=investment,
            known_at=snapshot.known_at,
            catalog_selection=snapshot.catalog(input_key),
        )

    def materialize(
        self,
        resolved: ResolvedFrameworkInputs,
        *,
        factors: FactorMaterializationService,
        signals: SignalMaterializationService,
    ) -> tuple[MaterializedSourceInput, ...]:
        # Reuse the existing persistent caches; this small memo only avoids duplicate calls within
        # one experiment. No new data tree or branch-owned copy is created.
        factor_memo: dict[str, FactorMaterializationResult] = {}
        signal_memo: dict[str, SignalMaterializationResult] = {}
        results: list[MaterializedSourceInput] = []
        for branch in resolved.branches:
            for source in branch.sources:
                key = sha256_hexdigest(
                    {"context": source.context.run_context_id, "request": source.factor_request}
                )
                if key not in factor_memo:
                    inputs = getattr(
                        self._contexts, "defer_required_inputs", self._contexts.load_required_inputs
                    )(source.context)
                    factor_memo[key] = factors.materialize(inputs, source.factor_request)
                factor_result = factor_memo[key]
                signal_key = sha256_hexdigest(
                    {
                        "factors": key,
                        "views": tuple(v.signal_fingerprint for v in source.signal_views),
                    }
                )
                if signal_key not in signal_memo:
                    signal_memo[signal_key] = signals.materialize(
                        factor_result, signal_views=source.signal_views
                    )
                results.append(
                    MaterializedSourceInput(
                        branch.framework, source.source_key, factor_result, signal_memo[signal_key]
                    )
                )
        return tuple(results)


def _subjects(
    pool: ResolvedAssetPool,
    selection: SubjectSelection,
    catalog: ResolvedAssetSelection | None = None,
) -> tuple[tuple[str, ...], tuple[UUID, ...]]:
    if catalog is not None:
        if catalog.missing_master:
            raise FrameworkInputError("unified_asset_metadata_incomplete")
        keys = tuple(sorted(i.security_key for i in catalog.identities))
        if len(set(keys)) != len(keys) or (
            selection.mode == "subset" and set(keys) != set(selection.subject_keys)
        ):
            raise FrameworkInputError("snapshot_catalog_subject_scope_differs")
        return keys, tuple(i.security_sid for i in catalog.identities)
    identities: dict[str, UUID] = {}
    for state in pool.asset_states:
        if state.population_available:
            if (
                state.security_key in identities
                and identities[state.security_key] != state.security_sid
            ):
                raise FrameworkInputError("source_subject_identity_ambiguous")
            identities[state.security_key] = state.security_sid
    chosen = set(identities) if selection.mode == "all_pool" else set(selection.subject_keys)
    if not chosen or not chosen <= identities.keys():
        raise FrameworkInputError("selected_subject_unavailable_in_source")
    return tuple(sorted(chosen)), tuple(sorted({identities[k] for k in chosen}, key=str))


def _model_request(branch: StrategyBranch, signal_ids: dict[str, str]) -> ModelRunRequest:
    choice = branch.signals.model
    definition = current_research_method_registry().model(choice.family_key)
    if choice.parameter_preset_key is not None:
        # Current ModelRunRequest accepts training presets, not standalone hyperparameter overrides.
        raise FrameworkInputError("model_parameter_override_not_supported_by_runtime")
    if (
        isinstance(branch.signals.output, ScalarOutput)
        and definition.execution_mode == "supervised"
    ):
        raise FrameworkInputError("supervised_portfolio_target_requires_declared_label_adapter")
    # Use the same taxonomy as the v0.24 draft builder. Bind dimensions in model
    # input order, not source/factor presentation order, and include them in identity.
    dimensions: tuple[str, ...] = ()
    if choice.family_key == "hierarchical_weighted_mean":
        definitions = {item.definition_id: item for item in load_factor_registry().definitions}
        selected = {item.signal_key: item.definition_id for item in branch.signals.factors}
        dimensions = tuple(
            research_taxonomy(definitions[selected[key]]).primary_dimension_key
            for key in choice.ordered_signal_keys
        )
    request = ModelRunRequest(
        model_member_id="model."
        + sha256_hexdigest(
            {
                "selection": choice.model_dump(mode="json"),
                "signals": signal_ids,
                **({"dimension_keys": dimensions} if dimensions else {}),
            }
        )[:24],
        family_key=choice.family_key,
        ordered_signal_definition_ids=tuple(signal_ids[k] for k in choice.ordered_signal_keys),
        target_key=choice.target_key,
        training_preset_key=choice.training_preset_key,
        dimension_keys=dimensions,
    )
    validate_model_request(request)
    return request


def align_framework_features(
    resolved: ResolvedFrameworkInputs,
    materialized: tuple[MaterializedSourceInput, ...],
    *,
    decisions: pd.DataFrame,
    maximum_age: timedelta,
) -> dict[tuple[str, str], pd.DataFrame]:
    """Provide native-subject features to model assembly, preserving all input lineage."""
    by_source = {(m.framework, m.source_key): m for m in materialized}
    expected = {(b.framework, s.source_key) for b in resolved.branches for s in b.sources}
    if len(by_source) != len(materialized) or set(by_source) != expected:
        raise FrameworkInputError("materialized_sources_do_not_match_resolved_plan")
    result: dict[tuple[str, str], pd.DataFrame] = {}
    for branch in resolved.branches:
        for source in branch.sources:
            item = by_source[(branch.framework, source.source_key)]
            expected_context = source.context.bind_factor_dataset_ids(
                item.factors.dataset_revision_ids
            )
            if item.factors.context.run_context_id != expected_context.run_context_id:
                raise FrameworkInputError("materialized_source_context_mismatch")
            if (
                item.signals.factor_materialization.materialization_id
                != item.factors.materialization_id
            ):
                raise FrameworkInputError("materialized_signal_factor_mismatch")
            rows = load_signal_rows(item.signals, axis="security_panel")
            for signal_key, signal_id in source.signal_bindings:
                native = rows.loc[rows.signal_definition_id == signal_id]
                if native.empty:
                    raise FrameworkInputError("materialized_signal_missing")
                result[(branch.framework, signal_key)] = align_signal_to_decisions(
                    native,
                    decisions,
                    subject_sids=tuple(str(sid) for sid in source.context.available_security_sids),
                    maximum_age=maximum_age,
                )
    return result
