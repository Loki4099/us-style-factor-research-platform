from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from style_rotation.v022.catalog import load_catalog_release
from style_rotation.v022.processing_runtime import (
    MOVING_AVERAGE_RATIO_IMPLEMENTATION,
    TOTAL_RETURN_IMPLEMENTATION,
    Panel,
    cross_sectional_centered_rank,
    execute_catalog_node,
    execute_representative_graph,
)

PROJECT_ROOT = Path(__file__).parents[2]


def test_centered_rank_preserves_ties_missing_values_and_direction() -> None:
    session = date(2026, 1, 2)
    values = {
        ("A", session): Decimal("1"),
        ("B", session): Decimal("2"),
        ("C", session): Decimal("2"),
        ("D", session): None,
    }
    positive = cross_sectional_centered_rank(values, direction=1)
    negative = cross_sectional_centered_rank(values, direction=-1)

    assert positive[("A", session)] == Decimal("-1.000000000000000000")
    assert positive[("B", session)] == Decimal("0.500000000000000000")
    assert positive[("C", session)] == Decimal("0.500000000000000000")
    assert positive[("D", session)] is None
    assert negative[("A", session)] == Decimal("1.000000000000000000")


def test_three_representative_chains_execute_to_one_aggregation() -> None:
    start = date(2025, 1, 1)
    adjusted: Panel = {}
    raw: Panel = {}
    volume: Panel = {}
    for offset in range(205):
        session = start + timedelta(days=offset)
        for asset, slope, traded_volume in (
            ("A", Decimal("1.0"), Decimal("1000")),
            ("B", Decimal("0.5"), Decimal("2000")),
            ("C", Decimal("0.1"), Decimal("4000")),
        ):
            value = Decimal("100") + slope * Decimal(offset)
            adjusted[(asset, session)] = value
            raw[(asset, session)] = value
            volume[(asset, session)] = traded_volume

    execution = execute_representative_graph(
        adjusted_close=adjusted,
        close_raw=raw,
        volume_raw=volume,
    )
    final_session = start + timedelta(days=204)

    assert len(execution.features) == 9
    assert execution.features["return_continuation__w120"][("A", final_session)] == (
        Decimal("1.000000000000000000")
    )
    assert execution.features["low_illiquidity_quality__w20"][("C", final_session)] == (
        Decimal("1.000000000000000000")
    )
    assert execution.features["price_cross_above_ma__s1_l200"][("A", final_session)] == 0
    assert execution.aggregated_signal[("A", final_session)] is not None
    assert execution.aggregated_signal[("C", final_session)] is not None


def test_catalog_return_and_moving_average_variants_use_typed_node_dispatch() -> None:
    catalog = load_catalog_release(
        PROJECT_ROOT / "v0.22/catalogs/releases/catalog_release.v0.22.6.json"
    ).bundle.processing
    supported = tuple(
        node
        for node in catalog.nodes
        if node.implementation_key
        in {TOTAL_RETURN_IMPLEMENTATION, MOVING_AVERAGE_RATIO_IMPLEMENTATION}
    )
    assert len(supported) == 10
    start = date(2024, 1, 1)
    close: Panel = {
        (asset, start + timedelta(days=offset)): Decimal(100 + offset + ordinal)
        for offset in range(300)
        for ordinal, asset in enumerate(("A", "B"))
    }

    for node in supported:
        execution = execute_catalog_node(
            node.implementation_key,
            parameters=node.parameters,
            input_ports={"close_adj": close},
        )
        expected_ports = {
            item.port_key for item in node.ports if item.direction == "output"
        }
        assert set(execution.output_ports) == expected_ports
        assert all(
            panel[("A", start + timedelta(days=299))] is not None
            for panel in execution.output_ports.values()
        )
