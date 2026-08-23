from __future__ import annotations

from pathlib import Path


def test_capital_gains_migration_is_append_only_and_fail_closed() -> None:
    sql = Path(
        "migrations/versions/20260823_144_v023_capital_gains.py"
    ).read_text(encoding="utf-8")

    assert 'down_revision = "20260823_143_v023_etf_context"' in sql
    assert "ALTER TABLE data.corporate_action" not in sql
    assert "CREATE TABLE data.v023_capital_gain_distribution" in sql
    assert "CREATE TABLE data.v023_alternate_capital_gain_distribution" in sql
    assert "v0.23.etf_daily_market_actions.v1" in sql
    assert sql.count("lineage.reject_record_mutation") == 2
    assert "Cannot downgrade with v0.23 Capital Gains observations" in sql
