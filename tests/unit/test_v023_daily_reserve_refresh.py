from __future__ import annotations

from unittest.mock import MagicMock

from style_rotation.data.refresh.reserve import DailyReserveRefreshService
from style_rotation.data.refresh.runtime import Exact20DailyRefreshRuntime


def test_calendar_sequence_joins_definition_for_calendar_key() -> None:
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.scalar.return_value = 7
    service = DailyReserveRefreshService(engine)

    assert service._next_calendar_version("XNYS") == 7

    statement, parameters = connection.scalar.call_args.args
    sql = str(statement)
    assert "catalog.calendar_version version" in sql
    assert "catalog.calendar_definition definition" in sql
    assert "definition.calendar_key=:calendar_key" in sql
    assert parameters == {"calendar_key": "XNYS"}


def test_dataset_sequence_uses_bound_dataset_key() -> None:
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.scalar.return_value = 4
    service = DailyReserveRefreshService(engine)

    assert service._next_dataset_version("dgs3mo_canonical") == 4

    statement, parameters = connection.scalar.call_args.args
    assert "dataset_key=:dataset_key" in str(statement)
    assert parameters == {"dataset_key": "dgs3mo_canonical"}


def test_failed_refresh_retry_uses_bounded_exponential_backoff() -> None:
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.scalar.return_value = False
    runtime = object.__new__(Exact20DailyRefreshRuntime)
    runtime._engine = engine

    assert runtime._retry_due("cycle-fingerprint") is False

    statement, parameters = connection.scalar.call_args.args
    sql = str(statement)
    assert "900*power(2,generation_ordinal-1)" in sql
    assert "LEAST(21600" in sql
    assert parameters == {"cycle": "cycle-fingerprint"}
