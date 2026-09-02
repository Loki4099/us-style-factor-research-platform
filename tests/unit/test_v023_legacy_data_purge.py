from __future__ import annotations

from pathlib import Path


def test_legacy_purge_gate_is_explicit_and_not_a_general_delete_bypass() -> None:
    source = Path(
        "migrations/versions/20260831_199_legacy_purge_gate.py"
    ).read_text(encoding="utf-8")

    assert 'revision = "20260831_199_legacy_purge_gate"' in source
    assert 'down_revision = "20260831_198_prod_super_stage"' in source
    assert len("20260831_199_legacy_purge_gate") <= 32
    assert "style_rotation.legacy_purge" in source
    assert "v0.23-legacy-purge" in source
    assert "TG_OP = 'DELETE'" in source
