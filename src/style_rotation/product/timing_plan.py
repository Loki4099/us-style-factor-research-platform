"""Resolve the full, fixed-origin anchor window through the Asset Pool gateway."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.refresh.production_current import ProductionCurrentRefreshResult
from style_rotation.experiment.run_context import ResolvedRunWindow, RunContextRequest
from style_rotation.product.timing import ProductTimingConfiguration, TimingProductError


@dataclass(frozen=True)
class TimingAnchorPlanFactory:
    asset_pools: AssetPoolService
    data_root: Path

    def __call__(
        self, configuration: ProductTimingConfiguration, refresh: ProductionCurrentRefreshResult
    ) -> RunContextRequest:
        pool = self.asset_pools.resolve(
            profile="production_current", activation_channel=refresh.activation_channel
        )
        completed = date.fromisoformat(refresh.target_session)
        if pool.head_generation != refresh.head_generation or pool.coverage_end != completed:
            raise TimingProductError("timing_plan_refresh_head_changed")
        states = [
            s
            for s in pool.asset_states
            if s.security_sid == configuration.anchor_security_sid
            and s.security_key == configuration.anchor_security
            and s.population_available
        ]
        keys = {s.calendar_key for s in states}
        if len(keys) != 1:
            raise TimingProductError("timing_plan_anchor_is_not_available")
        start = configuration.history_start_session
        if any(
            pool.binding(role).coverage_start > start for role in ("calendar", "valuation_market")
        ):
            raise TimingProductError("timing_plan_fixed_history_is_not_retained")
        frame = self.asset_pools.load_dataset(
            pool, role="calendar", data_root=self.data_root, start=start, end=completed
        )
        frame = frame.loc[frame.calendar_key.isin(keys)].copy()
        sessions = tuple(sorted(set(pd.to_datetime(frame.session_date).dt.date)))
        if len(sessions) < 2 or sessions[0] != start or sessions[-1] != completed:
            raise TimingProductError("timing_plan_calendar_does_not_cover_fixed_history")
        window = ResolvedRunWindow(
            start,
            completed,
            start,
            start,
            start,
            start,
            sessions[1],
            sessions[-2],
            completed,
            completed,
        )
        return RunContextRequest(
            profile="production_current",
            activation_channel=pool.activation_channel,
            window=window,
            factor_dataset_ids=(),
            # Resolve the current head again; the source verifies its generation
            # before loading the immutable revision recorded in RunContext.
            asset_pool_revision_id=None,
            asset_selection_mode="subset",
            selected_security_sids=(configuration.anchor_security_sid,),
        )
