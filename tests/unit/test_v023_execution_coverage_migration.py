from __future__ import annotations

import importlib.util
from pathlib import Path


def test_v023_execution_coverage_uses_dataset_calendar_intersection() -> None:
    path = (
        Path(__file__).parents[2]
        / "migrations/versions/20260823_145_v023_execution_coverage.py"
    )
    spec = importlib.util.spec_from_file_location("v023_execution_coverage", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sql = module._function_sql(calendar_intersection=True)
    assert "greatest(" in sql
    assert "least(" in sql
    assert "catalog.calendar_session" in sql
    assert "CREATE OR REPLACE FUNCTION" in sql
    assert "DROP TRIGGER" not in sql
