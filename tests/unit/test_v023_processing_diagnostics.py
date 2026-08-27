from __future__ import annotations

import pandas as pd

from style_rotation.experiment.diagnostics.calculations import (
    calculate_processing_edge_diagnostic,
    calculate_processing_node_diagnostic,
)


def _panel(rows: list[list[float]]) -> pd.Series:
    assets = ["a", "b", "c", "d"]
    dates = pd.to_datetime(["2026-01-02", "2026-01-09"])
    index = pd.MultiIndex.from_product(
        [assets, dates], names=["asset_id", "session_date"]
    )
    by_asset = [value for asset in range(4) for value in (rows[0][asset], rows[1][asset])]
    return pd.Series(by_asset, index=index, dtype="float64")


def test_continuous_node_metrics_cover_ic_direction_spread_and_periods() -> None:
    values = _panel([[1, 2, 3, 4], [4, 3, 2, 1]])
    targets = _panel([[10, 20, 30, 40], [40, 30, 20, 10]])
    mask = pd.Series(True, index=values.index)

    summary = calculate_processing_node_diagnostic(
        node_fingerprint="a" * 64,
        values=values,
        forward_returns=targets,
        candidate_mask=mask,
        frequency="weekly",
        metric_family="continuous",
        direction=-1,
    )

    assert summary.coverage_ratio == 1.0
    assert summary.mean_rank_ic == 1.0
    assert summary.direction_adjusted_mean_rank_ic == -1.0
    assert summary.mean_top_bottom_return_spread == 30.0
    assert len(summary.periods) == 2


def test_constant_context_is_explicit_na() -> None:
    values = _panel([[1, 1, 1, 1], [2, 2, 2, 2]])
    mask = pd.Series(True, index=values.index)

    summary = calculate_processing_node_diagnostic(
        node_fingerprint="b" * 64,
        values=values,
        forward_returns=values,
        candidate_mask=mask,
        frequency="monthly",
        metric_family="continuous",
        context_constant_across_assets=True,
    )

    assert summary.eligible is False
    assert summary.reason_code == "context_constant_across_assets"
    assert summary.mean_rank_ic is None


def test_event_and_edge_metrics_remain_descriptive() -> None:
    events = _panel([[0, 1, 0, 1], [1, 1, 0, 0]])
    targets = _panel([[1, 2, 3, 4], [4, 3, 2, 1]])
    mask = pd.Series(True, index=events.index)
    event_summary = calculate_processing_node_diagnostic(
        node_fingerprint="c" * 64,
        values=events,
        forward_returns=targets,
        candidate_mask=mask,
        frequency="weekly",
        metric_family="event",
    )
    parent_summary = calculate_processing_node_diagnostic(
        node_fingerprint="d" * 64,
        values=targets,
        forward_returns=targets,
        candidate_mask=mask,
        frequency="weekly",
        metric_family="continuous",
    )
    edge = calculate_processing_edge_diagnostic(
        parent_fingerprint="d" * 64,
        child_fingerprint="c" * 64,
        parent_values=targets,
        child_values=events,
        parent_summary=parent_summary,
        child_summary=event_summary,
    )

    assert event_summary.activity_rate == 0.5
    assert event_summary.mean_conditional_return == 3.25
    assert edge.note == "descriptive_change_not_causal_contribution"
    assert edge.common_observation_count == 8
