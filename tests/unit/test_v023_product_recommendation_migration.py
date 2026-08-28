from pathlib import Path


def test_product_recommendation_storage_freezes_lkg_and_recovery_contracts() -> None:
    source = Path(
        "migrations/versions/20260828_171_v023_product_recommendation.py"
    ).read_text(encoding="utf-8")

    assert 'revision = "20260828_171_product_reco"' in source
    assert 'down_revision = "20260828_170_result_intervals"' in source
    assert "v023_product_recommendation_member" in source
    assert "v023_recommendation_head_activation" in source
    assert "v023_current_recommendation_head" in source
    assert "previous_product_recommendation_id" in source
    assert "failed compare-and-swap" in source
    assert "bootstrap_research" in source
    assert "completed_oos_decision" in source
    assert "validate_v022_product_input_snapshot" in source
    assert "session_row.ordinal<first_row.ordinal AND NOT EXISTS" in source
    assert "v023_recommendation_work_item" in source
    assert "v023_recommendation_attempt" in source
    assert "Recommendation work ledger records cannot be deleted" in source
    assert "Cannot downgrade durable Product Recommendation state" in source
