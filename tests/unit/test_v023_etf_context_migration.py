import importlib.util
from pathlib import Path

import pytest


def test_v023_asset_context_migration_is_append_only_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = Path("migrations/versions/20260823_143_v023_etf_context.py")
    spec = importlib.util.spec_from_file_location("v023_etf_context_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    statements: list[str] = []
    monkeypatch.setattr(module.op, "execute", statements.append)

    module.upgrade()
    sql = "\n".join(statements)
    assert module.down_revision == "20260821_142_asset_export"
    assert "ADD COLUMN asset_context_class" in sql
    assert "v023_asset_context_class" in sql
    assert "GENERATED ALWAYS AS" in sql
    assert "UPDATE workspace.v022_compiled_execution_data_context" not in sql
    assert "asset_context_class IN ('etf','large_cap','other')" in sql

    statements.clear()
    module.downgrade()
    assert "Cannot downgrade with v0.23 classified Execution Contexts" in "\n".join(
        statements
    )
