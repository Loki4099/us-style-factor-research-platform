"""Resolve complete fixed input plans for candidate experiments and products."""

from dataclasses import dataclass

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.experiment.factor_session import data_service, window_projection
from style_rotation.experiment.framework_inputs import (
    FrameworkInputSnapshot,
    ResolvedFrameworkInputs,
)
from style_rotation.experiment.framework_snapshot import (
    build_framework_snapshot,
)
from style_rotation.experiment.run_context import ResolvedRunContext, ResolvedRunWindow
from style_rotation.experiment.signal_dates import factor_signal_ends
from style_rotation.factor.data_access import CatalogFactorDataService, FactorDataPlan


@dataclass(frozen=True)
class UnifiedFrameworkInputs:
    window: ResolvedRunWindow
    context: ResolvedRunContext
    resolved: ResolvedFrameworkInputs | None
    owned_data: CatalogFactorDataService | None
    owned_plan: FactorDataPlan | None
    snapshot: FrameworkInputSnapshot
    contexts: tuple[ResolvedRunContext, ...]

    def document(self):
        # Context identities contain fixed prices, membership, status and role bindings.
        # Wall-clock request time must not turn an unchanged input into a new run.
        return dict(
            policy="candidate_unified_product_inputs_v1",
            investment_context=self.context.run_context_id,
            source_contexts=sorted({c.run_context_id for c in self.contexts}),
            factor_plan=self.owned_plan.fingerprint if self.owned_plan is not None else None,
            resolved_sources=self.resolved.fingerprint if self.resolved is not None else None,
        )

    def require_current(self, sessions):
        from style_rotation.data.publication_readiness import generations, require_stable
        from style_rotation.experiment.compatibility_dependencies import compatibility_dependencies

        engine = getattr(sessions.pools, "_engine", None)
        boundary = generations(engine) if engine is not None else {}
        channels = {p.activation_channel for p in self.snapshot.pools}
        securities = {str(s) for c in self.contexts for s in c.available_security_sids} | {str(r.security_sid) for c in self.contexts for r in c.unified_valuation}
        if engine is not None:
            require_stable(engine, boundary, channels, securities)
        for pool in self.snapshot.pools:
            current = sessions.pools.resolve(
                profile=pool.profile, activation_channel=pool.activation_channel
            )
            roles = {
                b.dataset_role
                for c in self.contexts
                if c.activation_channel == pool.activation_channel
                for b in c.dataset_bindings
            }
            compact = all(c.compact_evidence_identity for c in self.contexts)
            changed = (
                compatibility_dependencies(current, securities=securities, roles=roles)
                != compatibility_dependencies(pool, securities=securities, roles=roles)
                if compact
                else current.asset_pool_revision_id != pool.asset_pool_revision_id
            )
            if changed:
                raise ValueError("framework_product_inputs_changed_during_run")
        for context in self.contexts:
            sessions.contexts.require_current_unified_inputs(context)
        if engine is not None:
            require_stable(engine, boundary, channels, securities)


def resolve_unified_framework_inputs(sessions, draft, *, profile="research_backtest"):
    selection = draft.selection
    owned = isinstance(selection, FactorExperimentSelection)
    projection = window_projection(sessions, selection, profile=profile) if owned else selection
    projected = draft.model_copy(update={"selection": projection})
    snapshot, (window, pools, _) = build_framework_snapshot(
        sessions, projected, profile=profile, with_window=True
    )
    if owned:
        data = data_service(sessions)
        execution_snapshot = snapshot.for_inputs(("investment",))
        context = sessions.resolver.resolve_investment(
            selection.investment, window=window, profile=profile, snapshot=execution_snapshot
        )
        ids = tuple(sorted({f.factor_id for b in selection.branches for f in b.signals.factors}))
        plan = data.resolve(
            ids,
            investment=selection.investment,
            start=window.input_history_start,
            end=window.result_end_session,
            profile=profile,
            pinned_pools=pools,
            unified_snapshot=snapshot,
            investment_pool_revision_id=context.asset_pool_revision_id,
            required_through=factor_signal_ends(
                selection, window.result_end_session, context.market_keys[0]
            ),
        )
        contexts = (context, *(g.context for g in plan.groups))
        return UnifiedFrameworkInputs(
            window, context, None, data, plan, execution_snapshot, contexts
        )
    resolved = sessions.resolver.resolve(
        selection, window=window, profile=profile, snapshot=snapshot
    )
    contexts = (resolved.investment, *(s.context for b in resolved.branches for s in b.sources))
    return UnifiedFrameworkInputs(
        window, resolved.investment, resolved, None, None, snapshot, contexts
    )
