from pathlib import Path


def test_cohort_admission_checks_warmup_only_at_interval_boundaries() -> None:
    sql = Path(
        "migrations/versions/20260826_165_v023_cohort_admission_boundaries.py"
    ).read_text(encoding="utf-8")

    assert "ready_boundary AS" in sql
    assert "boundary_history AS" in sql
    assert "boundary.ordinal-(NEW.required_history_sessions-1)" in sql
    assert "ROWS BETWEEN 503 PRECEDING" not in sql
    assert "invalid_live_count" in sql
