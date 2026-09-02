from __future__ import annotations

import importlib.util
from pathlib import Path


def test_current_recommendation_input_migration_is_fail_closed() -> None:
    path = (
        Path(__file__).resolve().parents[2]
        / "migrations"
        / "versions"
        / "20260830_185_current_recommendation_input.py"
    )
    source = path.read_text(encoding="utf-8")

    assert "product_consumable" in source
    assert "dataset_channel_activation" in source
    assert "input_purpose" in source
    assert "inputs_available_at > NEW.data_known_at" in source
    assert "activated_at > NEW.data_known_at" in source
    assert "current_input->>'input_snapshot_id'" in source
    assert "CREATE TRIGGER trg_v023_recommendation_current_input" in source


def test_current_recommendation_input_migration_has_one_parent() -> None:
    path = (
        Path(__file__).resolve().parents[2]
        / "migrations"
        / "versions"
        / "20260830_185_current_recommendation_input.py"
    )
    spec = importlib.util.spec_from_file_location("current_input_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.down_revision == "20260829_184_round_invariants"
