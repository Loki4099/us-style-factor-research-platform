from pathlib import Path


def test_aggregation_cache_guard_accepts_only_exact_fenced_research_purge() -> None:
    source = Path("migrations/versions/20260831_196_purge_cache_guard.py").read_text(
        encoding="utf-8"
    )

    assert len("20260831_196_purge_cache_guard") <= 32
    assert "lineage.research_purge_row_allowed" in source
    assert "TG_TABLE_SCHEMA,TG_TABLE_NAME,to_jsonb(OLD)" in source
    assert "style_rotation.research_purge" not in source
