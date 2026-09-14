"""Resolve explicit strategy timing inputs through the ordinary Factor library."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

import pandas as pd

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.experiment.compilation import DraftTimingSelection, ExperimentCompilationError
from style_rotation.experiment.run_context import RunContextService
from style_rotation.experiment.runtime import ExperimentPlan, ExperimentTimingBinding
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationService,
)
from style_rotation.product.timing_inputs import (
    TimingFactorInput,
    product_timing_stream_from_factors,
)
from style_rotation.strategy.timing_runtime import MarketTimingStream


class ExperimentTimingResolver:
    def __init__(
        self,
        asset_pools: AssetPoolService,
        run_contexts: RunContextService,
        factors: FactorMaterializationService,
        data_root: Path,
    ) -> None:
        self.asset_pools = asset_pools
        self.run_contexts = run_contexts
        self.factors = factors
        self.data_root = data_root

    def __call__(
        self, plan: ExperimentPlan, bindings: tuple[tuple[UUID, DraftTimingSelection], ...]
    ) -> ExperimentPlan:
        methods = {
            m.method_key: m for m in current_research_method_registry().market_timing_methods
        }
        streams: dict[DraftTimingSelection, MarketTimingStream] = {}
        resolved = []
        parent = self.run_contexts.resolve(plan.run_context_request)
        for cell_id, selection in bindings:
            if selection.method_key not in methods:
                raise ExperimentCompilationError("experiment_timing_method_is_unknown")
            method = methods[selection.method_key]
            if selection not in streams:
                pool = self.asset_pools.resolve(
                    profile=plan.run_context_request.profile,
                    activation_channel=selection.anchor_activation_channel,
                )
                states = [
                    s
                    for s in pool.asset_states
                    if s.security_key == selection.anchor_security
                    and s.population_available
                    and s.effective_from is not None
                ]
                sids = {s.security_sid for s in states}
                if len(sids) != 1:
                    raise ExperimentCompilationError("experiment_timing_anchor_is_unavailable")
                sid = next(iter(sids))
                start = min(s.effective_from for s in states if s.effective_from is not None)
                request = replace(
                    plan.run_context_request,
                    activation_channel=pool.activation_channel,
                    asset_pool_revision_id=pool.asset_pool_revision_id,
                    asset_selection_mode="subset",
                    selected_security_sids=(sid,),
                    window=replace(plan.run_context_request.window, input_history_start=start),
                )
                context = self.run_contexts.resolve(request)
                if context.market_keys != parent.market_keys or not set(
                    context.calendar_keys
                ).issubset(parent.calendar_keys):
                    raise ExperimentCompilationError("experiment_timing_anchor_market_differs")
                inputs = self.run_contexts.load_required_inputs(context)
                calendar = self.asset_pools.load_dataset(
                    pool, role="calendar", data_root=self.data_root
                )
                calendar = calendar.loc[calendar.calendar_key.isin(context.calendar_keys)].copy()
                calendar["session_date"] = pd.to_datetime(calendar.session_date).dt.date
                cutoffs = {
                    r.session_date: pd.Timestamp(r.close_at_utc).to_pydatetime()
                    for r in calendar.itertuples()
                    if start <= r.session_date <= request.window.result_end_session
                }
                materialized = self.factors.materialize(
                    inputs, FactorMaterializationRequest((selection.factor_definition_id,), start)
                )
                streams[selection] = product_timing_stream_from_factors(
                    TimingFactorInput(
                        method, selection.factor_definition_id, selection.anchor_security, sid
                    ),
                    materialized,
                    decision_cutoffs=cutoffs,
                )
            resolved.append(ExperimentTimingBinding(cell_id, method, streams[selection]))
        timed = replace(plan, timing_bindings=tuple(resolved))
        return replace(timed, task_id=uuid5(NAMESPACE_URL, timed.fingerprint))
