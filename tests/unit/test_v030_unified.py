from datetime import date

import pytest

from style_rotation.data.unified import compare_membership


def row(sid, begin, end=None):
    return dict(
        security_sid=sid,
        effective_from=date.fromisoformat(begin),
        effective_to=date.fromisoformat(end) if end else None,
    )


def test_equal_latest_lists_do_not_hide_historical_conflict():
    left = [row("a", "2020-01-01", "2020-02-01"), row("b", "2020-02-01")]
    right = [row("b", "2020-01-01")]
    differences = compare_membership(left, right, date(2020, 1, 1), date(2020, 3, 1))
    assert differences == [
        dict(start="2020-01-01", end_exclusive="2020-02-01", left_only=["a"], right_only=["b"])
    ]


def test_reentry_and_exclusive_exit_boundaries():
    rows = [row("a", "2020-01-01", "2020-02-01"), row("a", "2020-03-01")]
    assert compare_membership(rows, rows, date(2020, 1, 1), date(2020, 4, 1)) == []
    assert compare_membership(rows, [], date(2020, 2, 1), date(2020, 2, 28)) == []


def test_overlapping_member_intervals_are_errors_not_silently_deduplicated():
    with pytest.raises(ValueError, match="overlapping"):
        compare_membership(
            [row("a", "2020-01-01"), row("a", "2020-02-01")], [], date(2020, 1, 1), date(2020, 3, 1)
        )
