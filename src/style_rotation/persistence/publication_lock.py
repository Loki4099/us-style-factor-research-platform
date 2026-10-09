"""Publication coordination across API and worker processes; no long transactions."""

import hashlib
import time
from contextlib import contextmanager

from sqlalchemy import text


def lock_key(value):
    return int.from_bytes(hashlib.sha256(str(value).encode()).digest()[:8], "big", signed=True)


def transaction_lock(connection, key):
    if connection.dialect.name == "postgresql":
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key(key)})


@contextmanager
def build_leases(engine, keys, *, timeout=1800):
    if engine is None:
        yield
        return
    from style_rotation.runtime.task_policy import TASK_TIMINGS, require_current

    started = time.perf_counter()
    acquired = []
    # One connection for the entire sorted set, regardless of factor count.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        try:
            for key in sorted({lock_key(key) for key in keys}):
                while True:
                    require_current()
                    if connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}):
                        acquired.append(key)
                        break
                    if time.perf_counter() - started >= timeout:
                        raise TimeoutError("shared_publication_wait_timeout")
                    time.sleep(0.1)
            elapsed = time.perf_counter() - started
            timing = TASK_TIMINGS.get()
            if timing is not None:
                timing["publication_wait_seconds"] = (
                    timing.get("publication_wait_seconds", 0.0) + elapsed
                )
            require_current()
            yield
        finally:
            try:
                for key in reversed(acquired):
                    connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
            except BaseException:
                connection.invalidate()
                raise


@contextmanager
def build_lease(engine, key, *, timeout=1800):
    with build_leases(engine, (key,), timeout=timeout):
        yield
