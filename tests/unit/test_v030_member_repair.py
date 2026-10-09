from datetime import UTC, date, datetime, timedelta

import pytest

from style_rotation.data.ingestion.member_repair import canonical_security, restore_derived_exits
from style_rotation.data.unified import compare_membership

DAY = date(2026, 8, 18)
KNOWN = datetime(2026, 9, 30, tzinfo=UTC)
LINK = dict(
    alias_security_sid="VMRK",
    canonical_security_sid="EQR",
    effective_from=DAY,
    effective_to=None,
    known_at=KNOWN,
)


def test_identity_requires_both_effective_and_knowledge_dates():
    assert canonical_security("VMRK", DAY, [LINK], known_at=KNOWN) == "EQR"
    assert canonical_security("VMRK", DAY - timedelta(days=1), [LINK], known_at=KNOWN) == "VMRK"
    assert canonical_security("VMRK", DAY, [LINK], known_at=KNOWN - timedelta(seconds=1)) == "VMRK"
    assert canonical_security("AVB", DAY, [LINK], known_at=KNOWN) == "AVB"


def test_identity_conflict_and_cycle_fail():
    with pytest.raises(ValueError, match="ambiguous"):
        canonical_security("VMRK", DAY, [LINK, LINK], known_at=KNOWN)
    reverse = dict(LINK, alias_security_sid="EQR", canonical_security_sid="VMRK")
    with pytest.raises(ValueError, match="cycle"):
        canonical_security("VMRK", DAY, [LINK, reverse], known_at=KNOWN)


def test_comparison_splits_at_identity_boundary():
    left = [dict(security_sid="EQR", effective_from=date(2004, 1, 1), effective_to=None)]
    right = [dict(left[0], security_sid="VMRK")]
    diff = compare_membership(
        left, right, DAY - timedelta(days=1), DAY, identity_links=[LINK], known_at=KNOWN
    )
    assert len(diff) == 1 and diff[0]["end_exclusive"] == str(DAY)
    with pytest.raises(ValueError, match="overlapping"):
        compare_membership(left, left + right, DAY, DAY, identity_links=[LINK], known_at=KNOWN)


def test_repair_preserves_input_and_requires_exact_exit():
    row = dict(
        security_sid="x",
        effective_from=date(2004, 1, 1),
        effective_to=date(2026, 8, 27),
        source_fingerprint="prior",
        known_at=KNOWN - timedelta(days=60),
    )
    event = dict(security_sid="x", event_type="remove", effective_session="2026-08-27")
    result = restore_derived_exits([row], [event], observed_at=KNOWN, evidence_hash="verified")
    assert result[0]["effective_to"] is None
    assert row["effective_to"] == date(2026, 8, 27)
    assert result[0]["known_at"] == KNOWN
    with pytest.raises(ValueError, match="exact_interval"):
        restore_derived_exits(
            [row],
            [dict(event, effective_session="2026-08-26")],
            observed_at=KNOWN,
            evidence_hash="verified",
        )
    later = dict(row, effective_from=date(2026, 9, 1), effective_to=None)
    with pytest.raises(ValueError, match="later_membership"):
        restore_derived_exits([row, later], [event], observed_at=KNOWN, evidence_hash="verified")
