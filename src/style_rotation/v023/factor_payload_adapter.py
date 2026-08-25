from __future__ import annotations

import json
from collections.abc import Sequence

import pandas as pd

from style_rotation.v023.expression_runtime import ExpressionRuntime
from style_rotation.v023.factor_materialization import FactorMaterializationResult
from style_rotation.v023.signal_views import CompiledSignalView


def load_ordered_factor_panel(
    materialization: FactorMaterializationResult,
    *,
    ordered_definition_ids: Sequence[str],
) -> pd.DataFrame:
    """Load one verified materialization as an ordered float64 asset/date panel."""

    ordered = tuple(ordered_definition_ids)
    if not ordered or len(ordered) != len(set(ordered)):
        raise ValueError("ordered Factor payload definitions must be nonempty and unique")
    manifest = json.loads(materialization.manifest_path.read_text(encoding="utf-8"))
    if tuple(manifest.get("definition_ids", ())) != ordered:
        raise ValueError("Factor payload definition order differs from the compiled selection")
    partitions = manifest.get("partitions")
    if not isinstance(partitions, list) or not partitions:
        raise ValueError("Factor payload Manifest has no partitions")
    expected_columns = ("asset_id", "session_date", *ordered)
    frames: list[pd.DataFrame] = []
    for partition in partitions:
        if not isinstance(partition, dict) or not isinstance(
            partition.get("relative_path"), str
        ):
            raise ValueError("Factor payload partition identity is malformed")
        frame = pd.read_parquet(
            materialization.cache_directory / partition["relative_path"]
        )
        if tuple(frame.columns) != expected_columns:
            raise ValueError("Factor payload columns differ from the compiled selection")
        if len(frame) != partition.get("row_count"):
            raise ValueError("Factor payload partition row count differs from its Manifest")
        frames.append(frame)
    panel = pd.concat(frames, ignore_index=True)
    panel["asset_id"] = panel["asset_id"].astype(str)
    panel["session_date"] = pd.to_datetime(panel["session_date"])
    if panel.duplicated(["asset_id", "session_date"]).any():
        raise ValueError("Factor payload contains duplicate asset/session rows")
    if len(panel) != materialization.row_count:
        raise ValueError("Factor payload row count differs from its materialization result")
    panel = panel.sort_values(["session_date", "asset_id"], kind="stable")
    for definition_id in ordered:
        panel[definition_id] = pd.to_numeric(
            panel[definition_id], errors="coerce"
        ).astype("float64")
    return panel.set_index(["session_date", "asset_id"])[list(ordered)]


def evaluate_ordered_signal_views(
    panel: pd.DataFrame,
    *,
    signal_views: Sequence[CompiledSignalView],
) -> pd.DataFrame:
    if not signal_views:
        raise ValueError("Signal View evaluation requires at least one compiled view")
    if panel.index.names != ["session_date", "asset_id"]:
        raise ValueError("Factor panel requires canonical session_date/asset_id index")
    runtime_inputs = {
        str(column): panel[column].reorder_levels(["asset_id", "session_date"]).sort_index()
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
            ["session_date", "asset_id"]
        ).sort_index()
    return pd.DataFrame(outputs, dtype="float64")
