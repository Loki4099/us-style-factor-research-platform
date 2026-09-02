from __future__ import annotations

import pytest

from style_rotation.factor.construction_index import build_construction_index


def test_construction_index_covers_every_definition_and_ast() -> None:
    index = build_construction_index()

    assert len(index.entries) == 216
    assert len(index.index_fingerprint) == 64
    assert all(
        len(entry.expressions_by_node) == len(entry.graph.nodes)
        for entry in index.entries.values()
    )


def test_construction_index_resolves_only_nodes_from_definition_snapshot() -> None:
    index = build_construction_index()
    entry = index.entry("qlib.v0_9_7.KMID2")
    eligible = next(node for node in entry.graph.nodes if node.diagnostic_eligible)

    resolved = index.resolve_probe_nodes(
        entry.definition.definition_id,
        (eligible.node_fingerprint,),
    )

    assert tuple(resolved) == (eligible.node_fingerprint,)
    with pytest.raises(ValueError, match="not part of construction snapshot"):
        index.resolve_probe_nodes(entry.definition.definition_id, ("0" * 64,))


def test_construction_index_rejects_ineligible_and_duplicate_probe_nodes() -> None:
    index = build_construction_index()
    entry = next(
        candidate
        for candidate in index.entries.values()
        if any(not node.diagnostic_eligible for node in candidate.graph.nodes)
    )
    ineligible = next(node for node in entry.graph.nodes if not node.diagnostic_eligible)

    with pytest.raises(ValueError, match="not diagnostic eligible"):
        entry.resolve_nodes((ineligible.node_fingerprint,))
    with pytest.raises(ValueError, match="must be unique"):
        entry.resolve_nodes((ineligible.node_fingerprint, ineligible.node_fingerprint))
