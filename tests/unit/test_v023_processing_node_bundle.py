from __future__ import annotations

from datetime import date
from pathlib import Path
from uuid import UUID

import pandas as pd
import pytest

from style_rotation.experiment.diagnostics.contracts import (
    load_processing_diagnostic_policy,
)
from style_rotation.experiment.diagnostics.node_bundle import (
    ProcessingNodeBundleRequest,
    bundle_coverage,
    load_processing_node_values,
    missing_bundle_nodes,
    write_processing_node_bundle,
)


def _series(values: list[float]) -> pd.Series:
    index = pd.MultiIndex.from_product(
        [["spy", "rsp"], pd.to_datetime(["2025-12-31", "2026-01-02"])],
        names=["asset_id", "session_date"],
    )
    return pd.Series(values, index=index, dtype="float64")


def _request(nodes: tuple[str, ...]) -> ProcessingNodeBundleRequest:
    return ProcessingNodeBundleRequest(
        construction_snapshot_fingerprint="1" * 64,
        base_factor_materialization_fingerprint="2" * 64,
        dataset_publication_id=UUID("00000000-0000-0000-0000-000000000001"),
        asset_set_fingerprint="3" * 64,
        calculation_context_fingerprint="4" * 64,
        evaluation_start=date(2025, 12, 31),
        evaluation_end=date(2026, 1, 2),
        node_fingerprints=nodes,
        terminal_node_fingerprints=("f" * 64,),
    )


def test_bundle_is_multicolumn_partitioned_verified_and_reused(tmp_path: Path) -> None:
    nodes = ("a" * 64, "b" * 64)
    request = _request(nodes)
    policy = load_processing_diagnostic_policy().bundle_policy

    result = write_processing_node_bundle(
        root=tmp_path,
        request=request,
        outputs={nodes[0]: _series([1, 2, 3, 4]), nodes[1]: _series([4, 3, 2, 1])},
        policy=policy,
    )
    reused = write_processing_node_bundle(
        root=tmp_path,
        request=request,
        outputs={nodes[0]: _series([1, 2, 3, 4]), nodes[1]: _series([4, 3, 2, 1])},
        policy=policy,
    )

    assert result.partition_count == 2
    assert reused.reused is True
    coverage = bundle_coverage(
        root=tmp_path,
        context_fingerprint=request.context_fingerprint,
    )
    assert set(coverage) == set(nodes)
    assert missing_bundle_nodes(
        root=tmp_path,
        context_fingerprint=request.context_fingerprint,
        requested_nodes=(*nodes, "c" * 64),
    ) == ("c" * 64,)
    loaded = load_processing_node_values(result, node_fingerprints=(nodes[1],))
    assert tuple(loaded) == (nodes[1],)
    assert loaded[nodes[1]].to_dict() == _series([4, 3, 2, 1]).sort_index().to_dict()


def test_bundle_rejects_terminal_copy_and_mismatched_outputs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must not copy terminal"):
        _request(("f" * 64,))

    request = _request(("a" * 64,))
    with pytest.raises(ValueError, match="exactly match"):
        write_processing_node_bundle(
            root=tmp_path,
            request=request,
            outputs={"b" * 64: _series([1, 2, 3, 4])},
            policy=load_processing_diagnostic_policy().bundle_policy,
        )
