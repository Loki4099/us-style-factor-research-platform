from __future__ import annotations

import importlib


def test_m163_adds_append_only_daily_raw_snapshots(monkeypatch) -> None:
    module = importlib.import_module(
        "migrations.versions.20260826_163_v023_refresh_raw_snapshot"
    )
    statements: list[str] = []
    monkeypatch.setattr(module.op, "execute", statements.append)
    module.upgrade()
    sql = "\n".join(statements)
    assert module.down_revision == "20260826_162_v023_refresh_diag"
    assert "data.v023_refresh_raw_snapshot" in sql
    assert "request_fingerprint" in sql
    assert "reject_record_mutation" in sql
