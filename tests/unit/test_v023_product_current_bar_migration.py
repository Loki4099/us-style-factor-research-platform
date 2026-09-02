from __future__ import annotations

from pathlib import Path

PATH = Path("migrations/versions/20260831_197_product_current_bar.py")


def test_product_current_bar_migration_closes_overlay_aware_session_identity() -> None:
    source = PATH.read_text(encoding="utf-8")

    assert 'down_revision = "20260831_196_purge_cache_guard"' in source
    assert "CREATE OR REPLACE FUNCTION product.validate_v022_product_input_member" in source
    assert "expected_current" in source
    assert "data.v023_dataset_overlay_binding" in source
    assert "member_document->>'has_current_bar'" in source
    assert "expected_observed>=504 AND expected_current" in source
