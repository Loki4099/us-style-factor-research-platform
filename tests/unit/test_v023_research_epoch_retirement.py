from __future__ import annotations

import uuid
from typing import Any

import pytest

from style_rotation.v023.research_epoch_retirement import (
    _build_preview,
    _normalized_round_ids,
)


def _row(round_id: uuid.UUID, *, nonterminal: int = 0) -> dict[str, Any]:
    return {
        "research_round_id": round_id,
        "root_graph_draft_id": uuid.uuid5(uuid.NAMESPACE_URL, f"draft:{round_id}"),
        "draft_key": f"draft-{round_id}",
        "draft_status": "archived",
        "nonterminal_work_count": nonterminal,
    }


def test_preview_is_ordered_and_fingerprint_bound_to_active_rounds() -> None:
    retired = uuid.uuid4()
    retained = uuid.uuid4()
    preview = _build_preview((_row(retired, nonterminal=3), _row(retained)), (retained,))  # type: ignore[arg-type]

    assert preview.active_round_count == 2
    assert preview.retained_round_ids == (retained,)
    assert [item.research_round_id for item in preview.retirement_rounds] == [retired]
    assert preview.retirement_rounds[0].nonterminal_work_count == 3
    assert len(preview.preview_fingerprint) == 64


def test_preview_rejects_a_retained_round_that_is_not_active() -> None:
    with pytest.raises(ValueError, match="retained_round_not_active"):
        _build_preview(tuple(), (uuid.uuid4(),))


def test_retained_round_ids_must_be_unique_and_are_canonicalized() -> None:
    first = uuid.UUID(int=2)
    second = uuid.UUID(int=1)
    assert _normalized_round_ids((first, second)) == (second, first)
    with pytest.raises(ValueError, match="retained_round_duplicate"):
        _normalized_round_ids((first, first))
