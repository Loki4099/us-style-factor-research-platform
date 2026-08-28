from pathlib import Path


def test_result_interval_diagnostic_is_immutable_and_context_bound() -> None:
    source = Path(
        "migrations/versions/20260828_170_v023_result_interval_diagnostic.py"
    ).read_text(encoding="utf-8")

    assert 'revision = "20260828_170_result_intervals"' in source
    assert 'down_revision = "20260827_169_current_worker"' in source
    assert "v023_result_interval_diagnostic" in source
    assert "lineage.reject_record_mutation" in source
    assert "reserve_dataset_publication_id" in source
    assert "source_result_artifact_id" in source
    assert "Cannot downgrade published current Result interval diagnostics" in source
