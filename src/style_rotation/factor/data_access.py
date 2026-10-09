"""Resolve factor-owned inputs through existing AssetPool/RunContext/materialization services.

This layer owns no price reader, formula evaluator, database tables or publication engine.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID

import pandas as pd

from style_rotation.catalog.strategy_framework import InvestmentSelection, SubjectSelection
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import ActiveAssetPool, AssetPoolProfile, ResolvedAssetPool
from style_rotation.data.universe_identity import DATED_MEMBERSHIP_MODES, canonical_universe_key
from style_rotation.experiment.run_context import (
    ResolvedRunContext,
    ResolvedRunWindow,
    RunContextRequest,
    RunContextService,
)
from style_rotation.factor.catalog_contract import FactorCatalogContract, FactorCatalogEntry
from style_rotation.factor.input import definition_requires_full_history
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationResult,
    FactorMaterializationService,
    load_factor_dataset,
)
from style_rotation.factor.series import factor_dependency_roles
from style_rotation.signal.alignment import align_signal_to_decisions


class FactorDataError(ValueError):
    pass


def native_pool_channel(
    pools: FactorPoolBoundary, universe_key: str, profile: AssetPoolProfile
) -> str:
    """Resolve a fixed research reference through its declared production lane."""
    from style_rotation.data.production import PRODUCTION_LANES

    routes = getattr(pools, "list_active_routes", None)
    routes = routes if callable(routes) else pools.list_active
    active = routes(profile=profile)
    matches = [p.activation_channel for p in active if p.universe_key == universe_key]
    if profile == "production_current" and not matches:
        matches = [
            p.activation_channel
            for p in active
            if canonical_universe_key(p.universe_key) == canonical_universe_key(universe_key)
        ]
    if profile == "production_current" and not matches:
        research = routes(profile="research_backtest")
        source_channels = {p.activation_channel for p in research if p.universe_key == universe_key}
        channels = {
            lane.activation_channel
            for lane in PRODUCTION_LANES.values()
            if lane.research_source_channel in source_channels
        }
        matches = [p.activation_channel for p in active if p.activation_channel in channels]
    if len(matches) != 1:
        raise FactorDataError(f"native_factor_pool_not_unique:{universe_key}:{profile}")
    return matches[0]


class FactorPoolBoundary(Protocol):
    def list_active(
        self, *, profile: AssetPoolProfile | None = None
    ) -> tuple[ActiveAssetPool, ...]: ...

    def resolve(
        self,
        *,
        profile: AssetPoolProfile,
        activation_channel: str,
        asset_pool_revision_id: UUID | None = None,
    ) -> ResolvedAssetPool: ...

    def load_dataset(
        self,
        pool: ResolvedAssetPool,
        *,
        role: str,
        data_root: Path,
        start: date | None = None,
        end: date | None = None,
    ) -> pd.DataFrame: ...


@dataclass(frozen=True)
class FactorDataGroup:
    context: ResolvedRunContext
    entries: tuple[FactorCatalogEntry, ...]
    request: FactorMaterializationRequest


@dataclass(frozen=True)
class FactorDataPlan:
    groups: tuple[FactorDataGroup, ...]
    fingerprint: str


@dataclass(frozen=True)
class MaterializedCatalogFactor:
    entry: FactorCatalogEntry
    materialization: FactorMaterializationResult
    fingerprint: str

    def rows(self) -> pd.DataFrame:
        """Expose the preset identity without relabeling the persisted formula revision."""
        definition = next(
            d
            for d in load_factor_registry().definitions
            if d.definition_id == self.entry.formula_definition_id
        )
        key: Literal["factor_value_daily", "factor_context_value_daily"] = (
            "factor_value_daily"
            if definition.entity_axis == "security_panel"
            else "factor_context_value_daily"
        )
        native = load_factor_dataset(self.materialization, key)
        rows = native.loc[native.factor_definition_id == self.entry.formula_definition_id].copy(
            deep=True
        )
        if self.entry.output == "market_series" and "security_sid" in rows:
            if rows.security_sid.nunique() != 1:
                raise FactorDataError("fixed_market_preset_requires_single_security")
            rows = rows.drop(columns="security_sid")
        keys = ["session_date"] + (
            ["security_sid"] if self.entry.output == "analysis_assets" else []
        )
        if rows.empty or rows.duplicated(keys).any():
            raise FactorDataError("catalog_factor_rows_empty_or_duplicated")
        rows.insert(0, "factor_id", self.entry.factor_id)
        return rows.reset_index(drop=True)

    def align_market(self, decisions: pd.DataFrame, *, maximum_age: timedelta) -> pd.DataFrame:
        if self.entry.output != "market_series":
            raise FactorDataError("market_alignment_requires_market_series")
        # The existing alignment function operates on a subject axis. This is a named series,
        # never a fabricated tradable Security or a database identity.
        rows = self.rows().assign(security_sid=self.entry.factor_id)
        return align_signal_to_decisions(
            rows,
            decisions,
            subject_sids=(self.entry.factor_id,),
            maximum_age=maximum_age,
        ).drop(columns="security_sid")


class CatalogFactorDataService:
    def __init__(
        self,
        pools: FactorPoolBoundary,
        contexts: RunContextService,
        factors: FactorMaterializationService,
        *,
        data_root: Path,
        catalog: FactorCatalogContract | None = None,
    ) -> None:
        self._pools, self._contexts, self._factors = pools, contexts, factors
        self._data_root = data_root
        self._registry = load_factor_registry()
        resolved_catalog = catalog or self._registry.catalog
        if resolved_catalog is None:
            raise FactorDataError("factor_owned_catalog_required")
        self._catalog = resolved_catalog
        self._definitions = {d.definition_id: d for d in self._registry.definitions}

    @property
    def catalog(self) -> FactorCatalogContract:
        return self._catalog

    def resolve(
        self,
        factor_ids: tuple[str, ...],
        *,
        investment: InvestmentSelection,
        start: date,
        end: date,
        profile: AssetPoolProfile = "research_backtest",
        investment_pool_revision_id: UUID | None = None,
        pinned_pools: dict[str, ResolvedAssetPool] | None = None,
        unified_snapshot=None,
        required_through=None,
    ) -> FactorDataPlan:
        if not factor_ids or len(set(factor_ids)) != len(factor_ids) or start >= end:
            raise FactorDataError("invalid_factor_data_request")
        entries = {entry.factor_id: entry for entry in self._catalog.entries}
        if any(key not in entries or entries[key].visibility != "selectable" for key in factor_ids):
            raise FactorDataError("factor_not_selectable")
        if any(entries[key].formula_definition_id not in self._definitions for key in factor_ids):
            raise FactorDataError("catalog_formula_not_in_compute_release")
        # Pin each head once within a request. Never infer a reference from the investment market.
        pinned: dict[str, ResolvedAssetPool] = {}

        def pool_for(channel: str, revision: UUID | None = None) -> ResolvedAssetPool:
            if channel not in pinned:
                if (
                    channel == investment.activation_channel
                    and investment_pool_revision_id is not None
                ):
                    revision = investment_pool_revision_id
                if pinned_pools is not None:
                    pool = pinned_pools.get(channel)
                    if pool is None or (
                        revision is not None and pool.asset_pool_revision_id != revision
                    ):
                        raise FactorDataError("factor_pinned_pool_missing_or_changed")
                else:
                    pool = self._pools.resolve(
                        profile=profile, activation_channel=channel, asset_pool_revision_id=revision
                    )
                if pool.profile != profile or pool.activation_channel != channel:
                    raise FactorDataError("factor_pool_scope_mismatch")
                pinned[channel] = pool
            return pinned[channel]

        frozen_assets = None
        if unified_snapshot is not None:
            from style_rotation.experiment.framework_snapshot import FrozenSnapshotAssets

            assets = self._contexts._unified_assets
            if assets is None:
                raise FactorDataError("unified_asset_reader_not_configured")
            assets._candidate()
            if not unified_snapshot.unified_inputs or unified_snapshot.known_at is None:
                raise FactorDataError("factor_unified_snapshot_missing")
            expected_pools = {p.activation_channel: p for p in unified_snapshot.pools}
            if pinned_pools is None:
                pinned_pools = expected_pools
            elif pinned_pools != expected_pools:
                raise FactorDataError("factor_unified_pool_versions_differ")
            frozen_assets = FrozenSnapshotAssets(assets, unified_snapshot)

        groups: dict[tuple[str, tuple[str, ...] | None], list[FactorCatalogEntry]] = {}
        selections: dict[tuple[str, tuple[str, ...] | None], SubjectSelection] = {}
        for key in sorted(factor_ids):
            entry = entries[key]
            if entry.output == "analysis_assets":
                pool = pool_for(investment.activation_channel)
                selection = investment.selection
            else:
                if entry.native_universe_key is None:
                    raise FactorDataError("market_factor_native_universe_missing")
                if pinned_pools is not None:
                    channels = [
                        p.activation_channel
                        for p in pinned_pools.values()
                        if p.profile == profile
                        and (
                            canonical_universe_key(p.universe_key)
                            == canonical_universe_key(entry.native_universe_key)
                            if unified_snapshot is not None and unified_snapshot.catalogs
                            else p.universe_key == entry.native_universe_key
                        )
                    ]
                    if len(channels) != 1:
                        raise FactorDataError("factor_pinned_native_pool_not_unique")
                    channel = channels[0]
                else:
                    channel = native_pool_channel(self._pools, entry.native_universe_key, profile)
                pool = pool_for(channel)
                definition = self._definitions[entry.formula_definition_id]
                if definition.entity_axis == "security_panel":
                    subjects = {
                        i.subject_key for i in entry.inputs if i.binding == "fixed_security"
                    }
                    if len(subjects) != 1 or None in subjects:
                        raise FactorDataError("fixed_preset_subject_is_ambiguous")
                    selection = SubjectSelection(
                        mode="subset", subject_keys=tuple(sorted(s for s in subjects if s))
                    )
                else:
                    selection = SubjectSelection(mode="all_pool", subject_keys=())
            group_key = (
                pool.activation_channel,
                tuple(sorted(selection.subject_keys)) if selection.mode == "subset" else None,
            )
            groups.setdefault(group_key, []).append(entry)
            selections[group_key] = selection

        resolved = []
        for group_key, selected_entries in sorted(groups.items(), key=lambda item: str(item[0])):
            group_end = (
                max(required_through.get(e.factor_id, end) for e in selected_entries)
                if required_through
                else end
            )
            pool = pinned[group_key[0]]
            definitions = tuple(
                self._definitions[e.formula_definition_id] for e in selected_entries
            )
            roles = tuple(
                sorted(
                    {"calendar", "valuation_market"}.union(
                        *(factor_dependency_roles(self._registry, d) for d in definitions)
                    )
                )
            )
            try:
                bindings = [pool.binding(role) for role in roles]
            except LookupError as error:
                raise FactorDataError(
                    f"factor_input_dataset_unavailable:{group_key[0]}:{error}"
                ) from error
            if frozen_assets is None:
                coverage_start = max(pool.coverage_start, *(b.coverage_start for b in bindings))
                coverage_end = min(pool.coverage_end, *(b.coverage_end for b in bindings))
            else:
                references = [b for b in bindings if b.dataset_role != "valuation_market"]
                coverage_start = max(b.coverage_start for b in references)
                coverage_end = min(b.coverage_end for b in references)
            if group_end > coverage_end or start < coverage_start:
                raise FactorDataError(
                    f"factor_requested_window_outside_coverage:{group_key[0]}:{coverage_start}:{coverage_end}"
                )
            selection = selections[group_key]
            catalog = (
                unified_snapshot.catalog_for(pool.activation_channel, selection)
                if unified_snapshot is not None and unified_snapshot.catalogs
                else None
            )
            if catalog is not None:
                from style_rotation.experiment.catalog_scope import catalog_sessions

                # Framework admission already froze the complete warmup axis.
                # Do not subtract another lookback before that axis or acquire
                # extra evidence during compilation. Readiness below still
                # requires the full factor history on these admitted sessions.
                coverage_start = max(coverage_start, catalog.timeline.start)
                sessions = pd.DatetimeIndex(
                    catalog_sessions(
                        self._pools,
                        pool,
                        catalog,
                        data_root=self._data_root,
                        start=coverage_start,
                        end=group_end,
                    )
                )
            else:
                calendar = self._pools.load_dataset(
                    pool,
                    role="calendar",
                    data_root=self._data_root,
                    start=coverage_start,
                    end=group_end,
                )
                sessions = pd.DatetimeIndex(sorted(pd.to_datetime(calendar.session_date).unique()))
            output = sessions[(sessions.date >= start) & (sessions.date <= group_end)]
            if len(output) < 2:
                raise FactorDataError("factor_window_requires_two_native_sessions")
            first_position = int(sessions.get_loc(output[0]))
            history = max(d.history.input_history_sessions for d in definitions)
            history_position = (
                0
                if any(definition_requires_full_history(self._registry, d) for d in definitions)
                else max(0, first_position - history)
            )
            selection = selections[group_key]
            visible = {
                state.security_key: state.security_sid
                for state in pool.asset_states
                if state.population_available
            }
            if catalog is not None:
                visible = {item.security_key: item.security_sid for item in catalog.identities}
            if selection.mode == "subset" and not set(selection.subject_keys) <= visible.keys():
                raise FactorDataError("fixed_factor_security_unavailable")
            sids = (
                tuple(sorted({visible[k] for k in selection.subject_keys}, key=str))
                if selection.mode == "subset"
                else ()
            )
            context_result_start = start
            if frozen_assets is not None:
                # The compatibility run envelope includes a benchmark even for
                # factor-only work. Its result window starts at benchmark coverage;
                # factor history/output retain their own earlier native dates.
                context_result_start = max(start, pool.binding("benchmark_market").coverage_start)
            first_ready_position = max(
                first_position,
                history,
                int(sessions.searchsorted(pd.Timestamp(context_result_start))),
            )
            if first_ready_position >= len(sessions) - 1:
                raise FactorDataError("insufficient_history_for_native_window")
            window = ResolvedRunWindow(
                requested_start=context_result_start,
                requested_end=group_end,
                input_history_start=sessions[history_position].date(),
                first_factor_ready_session=sessions[first_ready_position].date(),
                first_model_prediction_session=sessions[first_ready_position].date(),
                first_decision_session=sessions[first_ready_position].date(),
                first_execution_session=sessions[first_ready_position + 1].date(),
                last_valid_decision_session=output[-2].date(),
                last_valid_execution_session=output[-1].date(),
                result_end_session=output[-1].date(),
            )
            request = RunContextRequest(
                profile=profile,
                activation_channel=pool.activation_channel,
                asset_pool_revision_id=pool.asset_pool_revision_id,
                window=window,
                factor_dataset_ids=(),
                asset_selection_mode=selection.mode,
                selected_security_sids=sids,
                history_dataset_roles=roles,
                result_dataset_roles=("benchmark_market", "calendar", "valuation_market"),
            )
            if frozen_assets is None:
                context = self._contexts.resolve(request)
            else:
                from style_rotation.data.asset_selection import ResolvedAssetSelection
                from style_rotation.data.investment_scope import InvestmentScope
                from style_rotation.experiment.unified_eligibility import (
                    resolve_investment_eligibility,
                )

                historical = (
                    selection.mode == "all_pool" and pool.membership_mode in DATED_MEMBERSHIP_MODES
                )
                scope = (
                    InvestmentScope(
                        "historical_pool",
                        (
                            catalog.timeline.membership_reference.universe_id
                            if catalog is not None
                            and catalog.timeline.membership_reference is not None
                            else pool.universe_definition_id
                        ),
                    )
                    if historical
                    else InvestmentScope(
                        "manual_members",
                        security_sids=(
                            sids
                            if selection.mode == "subset"
                            else tuple(sorted(visible.values(), key=str))
                        ),
                    )
                )
                timeline = scope.preparation_timeline(
                    frozen_assets,
                    start=window.input_history_start,
                    end=window.result_end_session,
                    membership_reference=(
                        catalog.timeline.membership_reference
                        if historical and catalog is not None
                        else None
                    ),
                )
                days = tuple(
                    day.date()
                    for day in sessions
                    if window.input_history_start <= day.date() <= window.result_end_session
                )
                qualification = resolve_investment_eligibility(
                    frozen_assets,
                    timeline,
                    known_at=unified_snapshot.known_at,
                    sessions=days,
                    factor_history_sessions=history,
                    model_readiness_sessions=0,
                    minimum_member_coverage_ratio=(
                        0.0 if pool.membership_mode == "fixed_research_selection" else 1.0
                    ),
                )
                context = self._contexts.resolve_qualified_unified(
                    request,
                    investment=qualification,
                    known_at=unified_snapshot.known_at,
                    catalog_selection=(
                        ResolvedAssetSelection(
                            timeline, frozen_assets.asset_identities(timeline.security_sids)
                        )
                        if catalog is not None
                        else None
                    ),
                )
            resolved.append(
                FactorDataGroup(
                    context,
                    tuple(selected_entries),
                    FactorMaterializationRequest(
                        tuple(sorted({d.definition_id for d in definitions})),
                        materialization_start=output[0].date(),
                        materialization_end=output[-1].date(),
                    ),
                )
            )
        groups_tuple = tuple(resolved)
        return FactorDataPlan(
            groups_tuple,
            sha256_hexdigest(
                [
                    {
                        "context": g.context.run_context_id,
                        "request": g.request,
                        "entries": [e.model_dump(mode="json") for e in g.entries],
                    }
                    for g in groups_tuple
                ]
            ),
        )

    def materialize(self, plan: FactorDataPlan) -> tuple[MaterializedCatalogFactor, ...]:
        results = []
        for group in plan.groups:
            inputs = getattr(
                self._contexts, "defer_required_inputs", self._contexts.load_required_inputs
            )(group.context)
            result = self._factors.materialize(inputs, group.request)
            for entry in group.entries:
                identity = sha256_hexdigest(
                    {
                        "factor_id": entry.factor_id,
                        "formula": entry.formula_definition_id,
                        "inputs": [i.model_dump(mode="json") for i in entry.inputs],
                        "native_universe": entry.native_universe_key,
                        "context": group.context.run_context_id,
                        "dataset": result.dataset(
                            "factor_value_daily"
                            if self._definitions[entry.formula_definition_id].entity_axis
                            == "security_panel"
                            else "factor_context_value_daily",
                            definition_id=entry.formula_definition_id,
                        ).revision_fingerprint,
                    }
                )
                results.append(MaterializedCatalogFactor(entry, result, identity))
        return tuple(results)
