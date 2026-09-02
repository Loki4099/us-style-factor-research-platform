from __future__ import annotations

import inspect
import uuid
from datetime import date

import pytest

from style_rotation.api.query import (
    _current_recommendation_projection,
    _decode_recommendation_cursor,
    _encode_recommendation_cursor,
    _recommendation_state,
)


def test_bootstrap_work_is_projected_before_the_future_oos_session() -> None:
    source = inspect.getsource(_current_recommendation_projection)

    assert 'work["source_kind"] == "bootstrap_research"' in source
    assert 'successor_session = work["cadence_session"]' in source
    assert 'successor_cutoff_at = work["work_decision_cutoff_at"]' in source


def test_recommendation_cursor_round_trips_exact_snapshot_identity() -> None:
    recommendation_id = uuid.uuid4()
    security_id = uuid.uuid4()
    fingerprint = "a" * 64

    cursor = _encode_recommendation_cursor(
        recommendation_id=recommendation_id,
        recommendation_fingerprint=fingerprint,
        last_rank=17,
        security_id=security_id,
    )

    assert _decode_recommendation_cursor(cursor) == {
        "recommendation_id": str(recommendation_id),
        "recommendation_fingerprint": fingerprint,
        "last_rank": 17,
        "security_id": str(security_id),
    }


@pytest.mark.parametrize("cursor", ["", "e30", "not-base64", "W10"])
def test_recommendation_cursor_rejects_malformed_identity(cursor: str) -> None:
    with pytest.raises(ValueError, match="cursor is invalid"):
        _decode_recommendation_cursor(cursor)


def test_pending_successor_preserves_last_known_good_recommendation() -> None:
    assert _recommendation_state(
        lifecycle="active",
        has_recommendation=True,
        recommendation_session=date(2026, 8, 21),
        successor_session=date(2026, 8, 28),
        successor_status="running",
        successor_root_cause_code=None,
    ) == ("pending_successor", True, True)


def test_failed_successor_preserves_last_known_good_as_degraded() -> None:
    assert _recommendation_state(
        lifecycle="active",
        has_recommendation=True,
        recommendation_session=date(2026, 8, 21),
        successor_session=date(2026, 8, 28),
        successor_status="failed",
        successor_root_cause_code="runtime_failed",
    ) == ("carried_forward_degraded", True, True)


def test_suspended_product_keeps_visible_non_executable_recommendation() -> None:
    assert _recommendation_state(
        lifecycle="suspended",
        has_recommendation=True,
        recommendation_session=date(2026, 8, 21),
        successor_session=None,
        successor_status="inactive",
        successor_root_cause_code=None,
    ) == ("suspended_non_executable", True, False)


@pytest.mark.parametrize("lifecycle", ["retired", "invalidated"])
def test_terminal_product_does_not_expose_current_recommendation(lifecycle: str) -> None:
    assert _recommendation_state(
        lifecycle=lifecycle,
        has_recommendation=True,
        recommendation_session=date(2026, 8, 21),
        successor_session=None,
        successor_status="inactive",
        successor_root_cause_code=None,
    ) == ("unavailable", False, False)
