from __future__ import annotations

from datetime import date, timedelta
from uuid import uuid4

import pytest

from style_rotation.data.logical_daily_bar import (
    _validate_market_materialization_bound,
    logical_daily_bar_statements,
)


def test_logical_daily_bar_queries_bound_every_physical_branch() -> None:
    history, market, adjusted_open = (
        str(statement) for statement in logical_daily_bar_statements()
    )

    assert "unnest(CAST(:asset_ids AS uuid[]))" in history
    assert history.count("session_date<=") == 2
    assert history.count("LIMIT :session_count") == 3
    assert "asset_id=requested.asset_id" in history
    assert "overlay_dataset_publication_id=:dataset" in history
    assert market.count("asset_id=ANY(CAST(:asset_ids AS uuid[]))") == 4
    assert market.count("session_date BETWEEN") == 4
    assert "overlay_dataset_publication_id=:dataset" in market
    assert "source_dataset_publication_id" in market
    for statement in (market, adjusted_open):
        assert "base.session_date<binding.overlay_start" in statement
        assert "DISTINCT ON (candidate.asset_id,candidate.session_date)" in statement
        assert "NOT EXISTS (\n           SELECT 1 FROM data.daily_bar replacement" not in statement
        assert statement.count("asset_id=ANY(CAST(:asset_ids AS uuid[]))") == 4


def test_market_materialization_is_bounded_before_query_execution() -> None:
    assets = tuple(uuid4() for _ in range(494))
    _validate_market_materialization_bound(assets, "2004-12-31", "2026-07-31")

    huge_assets = tuple(uuid4() for _ in range(5000))
    end = date(2026, 7, 31)
    start = end - timedelta(days=3000)
    with pytest.raises(RuntimeError, match="pre-query row budget"):
        _validate_market_materialization_bound(
            huge_assets, start.isoformat(), end.isoformat()
        )
