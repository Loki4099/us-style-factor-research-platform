from __future__ import annotations

from pathlib import Path


def test_suite_planning_failures_are_persistent_and_append_only() -> None:
    source = Path("migrations/versions/20260823_147_v023_suite_planning_failure.py").read_text(
        encoding="utf-8"
    )

    assert "v023_suite_runtime_planning_failure" in source
    assert "failure_details jsonb NOT NULL" in source
    assert "UNIQUE (research_suite_id,attempt_ordinal)" in source
    assert "lineage.reject_record_mutation()" in source
    assert 'down_revision = "20260823_146_v023_payload_epoch"' in source
