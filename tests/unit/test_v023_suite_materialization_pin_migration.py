from __future__ import annotations

from pathlib import Path


def test_suite_materialization_pin_is_suite_scoped_and_append_only() -> None:
    source = Path("migrations/versions/20260831_195_suite_materialization_pin.py").read_text(
        encoding="utf-8"
    )

    assert "experiment.v023_suite_materialization_binding" in source
    assert "research_suite_id uuid NOT NULL UNIQUE" in source
    assert "graph_factor_materialization_binding_id uuid NOT NULL" in source
    assert "trg_v023_suite_materialization_append_only" in source
    assert "materialization_activation" not in source
    assert "DISTINCT ON" not in source
    assert len("20260831_195_suite_mat_pin") <= 32
