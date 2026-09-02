from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DatabaseFailure:
    code: str
    sqlstate: str | None
    retryable: bool
    halt_worker: bool


def classify_database_failure(error: BaseException) -> DatabaseFailure | None:
    """Classify a wrapped SQLAlchemy/DBAPI failure from its full exception chain."""

    chain = tuple(_exception_chain(error))
    sqlstate = next(
        (
            value
            for item in chain
            if isinstance(
                value := (
                    getattr(item, "sqlstate", None) or getattr(item, "pgcode", None)
                ),
                str,
            )
        ),
        None,
    )
    evidence = " ".join(str(item) for item in chain).lower()

    if sqlstate == "53100" and (
        "shared memory" in evidence or "shared-memory" in evidence
    ):
        return DatabaseFailure(
            "postgres_shared_memory_exhausted", sqlstate, True, True
        )
    if sqlstate == "53100":
        return DatabaseFailure("postgres_disk_full", sqlstate, False, True)
    if sqlstate == "53200":
        return DatabaseFailure("postgres_out_of_memory", sqlstate, False, True)
    if sqlstate == "53300":
        return DatabaseFailure("postgres_too_many_connections", sqlstate, True, False)
    if sqlstate == "57P01" or (sqlstate is not None and sqlstate.startswith("08")):
        return DatabaseFailure(
            "postgres_temporarily_unavailable", sqlstate, True, False
        )
    if any(bool(getattr(item, "connection_invalidated", False)) for item in chain):
        return DatabaseFailure("postgres_connection_invalidated", None, True, False)
    return None


def bounded_exception_message(error: BaseException, *, limit: int = 1500) -> str:
    if limit < 1:
        raise ValueError("Exception message limit must be positive")
    normalized = " ".join(str(error).split())
    return normalized[:limit]


def _exception_chain(error: BaseException) -> Iterator[BaseException]:
    pending: list[BaseException] = [error]
    observed: set[int] = set()
    while pending:
        item = pending.pop(0)
        identity = id(item)
        if identity in observed:
            continue
        observed.add(identity)
        yield item
        for attribute in ("orig", "__cause__", "__context__"):
            nested = getattr(item, attribute, None)
            if isinstance(nested, BaseException):
                pending.append(nested)
