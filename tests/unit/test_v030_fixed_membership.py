from datetime import date
from uuid import UUID

import pytest

from style_rotation.data.ingestion.fixed_membership import require_matching_members
from style_rotation.data.universe_identity import DATED_MEMBERSHIP_MODES


def row(sid, start, end=None):
    return dict(
        security_sid=UUID(int=sid),
        effective_from=date.fromisoformat(start),
        effective_to=date.fromisoformat(end) if end else None,
    )


def test_fixed_pool_has_dated_membership_not_manual_scope():
    assert "fixed_research_selection" in DATED_MEMBERSHIP_MODES


def test_clipped_production_membership_can_match_full_history():
    history = [row(1, "2005-01-01"), row(2, "2021-02-26")]
    current = [row(1, "2012-01-01"), row(2, "2021-02-26")]
    require_matching_members(history, current, date(2012, 1, 1), date(2026, 9, 30))
    with pytest.raises(ValueError, match="conflict"):
        require_matching_members(history, current[:1], date(2012, 1, 1), date(2026, 9, 30))
    with pytest.raises(ValueError, match="conflict"):
        require_matching_members(
            history, [current[0], row(2, "2021-03-01")], date(2012, 1, 1), date(2026, 9, 30)
        )
    with pytest.raises(ValueError, match="overlapping"):
        require_matching_members(history + history, current, date(2012, 1, 1), date(2026, 9, 30))
