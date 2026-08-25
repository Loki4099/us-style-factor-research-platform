from __future__ import annotations

from pathlib import Path


def test_payload_invalidation_is_targeted_and_append_only() -> None:
    source = Path("migrations/versions/20260823_146_v023_payload_invalidation.py").read_text(
        encoding="utf-8"
    )

    assert "v023_payload_invalidation_event" in source
    assert "payload_manifest_id uuid NOT NULL" in source
    assert "payload_partition_id uuid NOT NULL" in source
    assert "payload_object_id uuid NOT NULL" in source
    assert "v023_node_execution_attempt" in source
    assert source.count("lineage.reject_record_mutation()") == 2
    assert "cache_epoch" not in source
