from __future__ import annotations

from pathlib import Path


def test_trainable_fold_checkpoints_are_fenced_and_append_only() -> None:
    source = Path("migrations/versions/20260824_148_v023_trainable_fold_checkpoint.py").read_text(
        encoding="utf-8"
    )

    assert "v023_trainable_fold_checkpoint" in source
    assert "graph_work_item_id uuid NOT NULL" in source
    assert "UNIQUE (graph_work_item_id,member_ordinal,matrix_fingerprint,fold_ordinal)" in source
    assert "lineage.reject_record_mutation()" in source
    assert 'revision = "20260824_148_v023_fold_ckpt"' in source
    assert 'down_revision = "20260823_147_v023_suite_failure"' in source
