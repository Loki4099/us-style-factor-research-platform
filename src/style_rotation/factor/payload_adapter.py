"""Read v0.24 Factor revisions into ordered, experiment-local matrices."""

from __future__ import annotations

from collections.abc import Sequence

import pandas as pd

from style_rotation.factor.expression_runtime import ExpressionRuntime
from style_rotation.factor.materialization import (
    FactorMaterializationResult,
    load_factor_dataset,
)
from style_rotation.signal.views import CompiledSignalView


def load_ordered_factor_panel(
    materialization: FactorMaterializationResult,
    *,
    ordered_definition_ids: Sequence[str],
) -> pd.DataFrame:
    """Pivot verified long-form rows without inventing a second Factor reader."""

    ordered = tuple(ordered_definition_ids)
    if not ordered or len(ordered) != len(set(ordered)):
        raise ValueError("ordered Factor definitions must be nonempty and unique")
    if not set(ordered).issubset(materialization.definition_ids):
        raise ValueError("Factor revision lacks a requested model feature")
    frame = load_factor_dataset(materialization, "factor_value_daily")
    frame = frame.loc[frame["factor_definition_id"].isin(ordered)].copy()
    frame["value"] = pd.to_numeric(frame["value"], errors="coerce").astype("float64")
    panel = frame.pivot(
        index=["session_date", "security_sid"],
        columns="factor_definition_id",
        values="value",
    )
    if any(key not in panel.columns for key in ordered):
        raise ValueError("Factor revision does not contain every ordered definition")
    return panel.loc[:, list(ordered)].sort_index()


def load_context_factor_panel(
    materialization: FactorMaterializationResult,
    *,
    ordered_definition_ids: Sequence[str],
) -> pd.DataFrame:
    ordered = tuple(ordered_definition_ids)
    frame = load_factor_dataset(materialization, "factor_context_value_daily")
    frame = frame.loc[frame["factor_definition_id"].isin(ordered)].copy()
    panel = frame.pivot(
        index="session_date",
        columns="factor_definition_id",
        values="value",
    )
    if any(key not in panel.columns for key in ordered):
        raise ValueError("Context Factor revision lacks a requested definition")
    return panel.loc[:, list(ordered)].sort_index()


def evaluate_ordered_signal_views(
    panel: pd.DataFrame,
    *,
    signal_views: Sequence[CompiledSignalView],
) -> pd.DataFrame:
    if not signal_views:
        raise ValueError("Signal View evaluation requires at least one compiled view")
    if panel.index.names != ["session_date", "security_sid"]:
        raise ValueError("Factor panel requires session_date/security_sid index")
    runtime_inputs = {
        str(column): panel[column].reorder_levels(["security_sid", "session_date"]).sort_index()
        for column in panel.columns
    }
    runtime = ExpressionRuntime(runtime_inputs)
    outputs: dict[str, pd.Series] = {}
    for view in signal_views:
        if view.source_definition_id not in runtime_inputs:
            raise ValueError("Signal View source is absent from the ordered Factor panel")
        evaluated = runtime.evaluate(view.expression)
        if not isinstance(evaluated, pd.Series):
            raise ValueError("Signal View terminal expression must be a Series")
        outputs[view.signal_view_id] = evaluated.reorder_levels(
            ["session_date", "security_sid"]
        ).sort_index()
    return pd.DataFrame(outputs, dtype="float64")


__all__ = [
    "evaluate_ordered_signal_views",
    "load_context_factor_panel",
    "load_ordered_factor_panel",
]
