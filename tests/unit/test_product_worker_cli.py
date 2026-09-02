from __future__ import annotations

import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError

from style_rotation.cli.product_worker import (
    _is_retryable_database_error,
    _next_database_retry_delay,
)


def test_product_worker_database_retry_delay_is_exponential_and_capped() -> None:
    assert _next_database_retry_delay(1.0, 30.0) == 2.0
    assert _next_database_retry_delay(20.0, 30.0) == 30.0
    assert _next_database_retry_delay(30.0, 30.0) == 30.0


@pytest.mark.parametrize(("current", "maximum"), [(0.0, 30.0), (1.0, 0.0)])
def test_product_worker_database_retry_delay_rejects_non_positive_values(
    current: float, maximum: float
) -> None:
    with pytest.raises(ValueError, match="positive"):
        _next_database_retry_delay(current, maximum)


def test_product_worker_retries_only_connectivity_database_failures() -> None:
    disconnected = OperationalError(
        "SELECT 1", {}, RuntimeError("socket closed"), connection_invalidated=True
    )
    sql_defect = ProgrammingError(
        "SELECT missing", {}, RuntimeError("column does not exist")
    )

    assert _is_retryable_database_error(disconnected)
    assert not _is_retryable_database_error(sql_defect)


class _PostgresFailure(RuntimeError):
    def __init__(self, message: str, sqlstate: str) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


def test_product_worker_does_not_blindly_retry_shared_memory_capacity_failure() -> None:
    shared_memory = OperationalError(
        "SELECT bars",
        {},
        _PostgresFailure("could not resize shared memory segment", "53100"),
    )

    assert not _is_retryable_database_error(shared_memory)
