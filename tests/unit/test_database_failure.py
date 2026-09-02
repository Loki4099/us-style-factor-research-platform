from __future__ import annotations

from sqlalchemy.exc import OperationalError

from style_rotation.runtime.database_failure import (
    bounded_exception_message,
    classify_database_failure,
)


class _PostgresFailure(RuntimeError):
    def __init__(self, message: str, sqlstate: str) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


def _wrapped(message: str, sqlstate: str) -> OperationalError:
    return OperationalError("SELECT governed_input", {}, _PostgresFailure(message, sqlstate))


def test_shared_memory_capacity_is_recognized_through_sqlalchemy_wrapper() -> None:
    failure = classify_database_failure(
        _wrapped("could not resize shared memory segment: No space left", "53100")
    )

    assert failure is not None
    assert failure.code == "postgres_shared_memory_exhausted"
    assert failure.sqlstate == "53100"
    assert failure.retryable
    assert failure.halt_worker


def test_database_failure_classification_distinguishes_operator_and_transient_cases() -> None:
    disk = classify_database_failure(_wrapped("No space left on device", "53100"))
    connections = classify_database_failure(_wrapped("too many connections", "53300"))
    contract = classify_database_failure(_wrapped("undefined column", "42703"))

    assert disk is not None and disk.code == "postgres_disk_full" and disk.halt_worker
    assert connections is not None and connections.retryable and not connections.halt_worker
    assert contract is None


def test_persisted_exception_message_is_bounded_and_single_line() -> None:
    message = bounded_exception_message(RuntimeError("line 1\n" + "x" * 5000))

    assert "\n" not in message
    assert len(message) == 1500
