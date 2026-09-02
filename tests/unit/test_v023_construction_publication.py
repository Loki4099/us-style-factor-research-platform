from __future__ import annotations

from style_rotation.factor.construction_index import construction_index
from style_rotation.factor.construction_publication import construction_snapshot_document


def test_construction_snapshot_document_is_complete_and_stable() -> None:
    index = construction_index()
    first = construction_snapshot_document(index)
    second = construction_snapshot_document(index)

    assert first == second
    assert first["definition_count"] == 216
    assert len(first["graphs"]) == 216  # type: ignore[arg-type]
    assert first["construction_index_fingerprint"] == index.index_fingerprint
