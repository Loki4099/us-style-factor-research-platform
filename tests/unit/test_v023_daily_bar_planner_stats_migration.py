from __future__ import annotations

from pathlib import Path


def test_daily_bar_planner_statistics_are_published_before_runtime_reads() -> None:
    source = Path(
        "migrations/versions/20260831_194_daily_bar_planner_stats.py"
    ).read_text(encoding="utf-8")

    assert "SET STATISTICS 1000" in source
    assert "CREATE STATISTICS data.v023_daily_bar_dataset_asset_session_stats" in source
    assert "ANALYZE data.daily_bar" in source
