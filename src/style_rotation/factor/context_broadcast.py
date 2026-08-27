from __future__ import annotations

import math
import uuid
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal

import pandas as pd

from style_rotation.runtime.aggregation_work_runtime import SignalManifestPoint


def broadcast_context_to_asset_panel(
    context_outputs: Mapping[str, pd.Series],
    *,
    candidate_asset_ids_by_date: Mapping[date, frozenset[uuid.UUID]],
    asset_keys_by_id: Mapping[uuid.UUID, str],
    known_at_by_date: Mapping[date, datetime],
    input_revision: str,
) -> dict[str, tuple[SignalManifestPoint, ...]]:
    if not input_revision.strip():
        raise ValueError("Context broadcast input revision must be nonempty")
    return {
        definition_id: _broadcast_one(
            definition_id,
            series,
            candidate_asset_ids_by_date=candidate_asset_ids_by_date,
            asset_keys_by_id=asset_keys_by_id,
            known_at_by_date=known_at_by_date,
            input_revision=input_revision,
        )
        for definition_id, series in context_outputs.items()
    }


def _broadcast_one(
    definition_id: str,
    series: pd.Series,
    *,
    candidate_asset_ids_by_date: Mapping[date, frozenset[uuid.UUID]],
    asset_keys_by_id: Mapping[uuid.UUID, str],
    known_at_by_date: Mapping[date, datetime],
    input_revision: str,
) -> tuple[SignalManifestPoint, ...]:
    if not isinstance(series.index, pd.MultiIndex) or series.index.names != [
        "asset_id",
        "session_date",
    ]:
        raise ValueError("Context output index must be (asset_id, session_date)")
    axes = set(series.index.get_level_values("asset_id"))
    if axes != {"__context__"}:
        raise ValueError("Context broadcast source must have exactly one __context__ axis")
    if series.index.has_duplicates:
        raise ValueError("Context broadcast source has duplicate sessions")
    points: list[SignalManifestPoint] = []
    for (_, raw_session), raw_value in series.sort_index().items():
        session = pd.Timestamp(raw_session).date()
        candidates = candidate_asset_ids_by_date.get(session)
        if candidates is None:
            continue
        known_at = known_at_by_date.get(session)
        if known_at is None:
            raise ValueError(f"Context broadcast lacks session-close time: {session}")
        value = float(raw_value)
        finite = math.isfinite(value)
        for asset_id in sorted(candidates, key=str):
            asset_key = asset_keys_by_id.get(asset_id)
            if asset_key is None:
                raise ValueError(f"Context broadcast asset lacks frozen key: {asset_id}")
            points.append(
                SignalManifestPoint(
                    asset_id=asset_id,
                    asset_key=asset_key,
                    decision_date=session,
                    signal_value=Decimal(str(value)) if finite else None,
                    known_at=known_at,
                    input_revision=input_revision,
                    missing_reason=None if finite else f"{definition_id}:context_missing",
                )
            )
    return tuple(points)
