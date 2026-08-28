from pathlib import Path


def test_product_input_activation_migration_validates_exact_product_channel() -> None:
    source = Path(
        "migrations/versions/20260828_174_v023_product_input_activation.py"
    ).read_text(encoding="utf-8")

    assert 'revision = "20260828_174_input_activation"' in source
    assert 'down_revision = "20260828_173_overlay_perf"' in source
    assert "dependency_count NOT IN (6,7)" in source
    assert "dependency.role='dataset_channel_activation'" in source
    assert "activation.channel_key='product_consumable'" in source
    assert "activation.dataset_publication_id=NEW.dataset_publication_id" in source
    assert "activation.gate_assessment_id=NEW.dataset_gate_assessment_id" in source
    assert "activation.activation_artifact_id" in source


def test_product_input_activation_column_correction_is_append_only() -> None:
    source = Path(
        "migrations/versions/20260828_175_v023_product_input_activation_column.py"
    ).read_text(encoding="utf-8")

    assert 'revision = "20260828_175_activation_column"' in source
    assert 'down_revision = "20260828_174_input_activation"' in source
    assert 'activation.activation_artifact_id' in source


def test_product_input_member_count_uses_resolved_overlay_rows() -> None:
    source = Path(
        "migrations/versions/20260828_176_v023_product_input_overlay_count.py"
    ).read_text(encoding="utf-8")

    assert 'revision = "20260828_176_input_overlay_count"' in source
    assert 'down_revision = "20260828_175_activation_column"' in source
    assert "data.v023_dataset_overlay_binding" in source
    assert "replacement.dataset_publication_id=input_row.dataset_publication_id" in source
