from __future__ import annotations

from pathlib import Path

PATH = Path("migrations/versions/20260831_198_product_supervised_stage.py")


def test_supervised_product_stage_requires_exact_active_model_state() -> None:
    source = PATH.read_text(encoding="utf-8")

    assert 'revision = "20260831_198_prod_super_stage"' in source
    assert len("20260831_198_prod_super_stage") <= 32
    assert 'down_revision = "20260831_197_product_current_bar"' in source
    assert "aggregation_version.execution_mode" in source
    assert "execution_mode='deterministic'" in source
    assert "execution_mode='supervised'" in source
    assert "state.execution_version_id=execution_version" in source
    assert "input.ordinal=NEW.input_count-1" in source
    assert "input.role='active_model_state'" in source
    assert "input.role<>'processing_manifest'" in source
