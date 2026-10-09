from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest

from style_rotation.data.ingestion.membership_head import require_observation_matches_history


def test_same_date_new_observation_must_match_even_without_extension():
    sid, extra = uuid4(), uuid4()
    day = date(2026, 9, 30)
    reference = SimpleNamespace(
        coverage_start=date(2004, 12, 31),
        coverage_end=day,
        identities=(),
        knowledge_cutoff_at=None,
        members=lambda _: (sid,),
    )
    require_observation_matches_history(reference, [sid], day)
    with pytest.raises(ValueError, match="same_date_observation_conflict"):
        require_observation_matches_history(reference, [sid, extra], day)
    with pytest.raises(ValueError, match="outside_verified_history"):
        require_observation_matches_history(reference, [sid], date(2026, 10, 1))


def test_freshness_requires_current_parser_policy_and_observation_date():
    from contextlib import nullcontext
    from unittest.mock import Mock

    from style_rotation.data.current_membership import CURRENT_MEMBERSHIP_PARSER_POLICY
    from style_rotation.runtime.freshness import membership_observation_current

    connection = Mock()
    engine = SimpleNamespace(connect=lambda: nullcontext(connection))
    pool = SimpleNamespace(membership_revision_id=uuid4())
    day = date(2026, 9, 30)
    connection.scalar.return_value = None
    assert not membership_observation_current(engine, pool, day)
    connection.scalar.return_value = date(2026, 9, 28)
    assert not membership_observation_current(engine, pool, day)
    connection.scalar.return_value = day
    assert membership_observation_current(engine, pool, day)
    query, parameters = connection.scalar.call_args.args
    assert "parser_policy" in str(query)
    assert parameters["policy"] == CURRENT_MEMBERSHIP_PARSER_POLICY
