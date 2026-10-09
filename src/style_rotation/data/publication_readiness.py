"""Durable scoped publication gates; observation generations are not data identity."""

import json
from contextlib import contextmanager, suppress
from contextvars import ContextVar

from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from style_rotation.core.canonical import sha256_hexdigest

_PUBLISHING = ContextVar("owned_data_publication", default=None)
_OWNER = ContextVar("data_publication_owner", default=None)


def _fence_write(connection, cursor, statement, parameters, context, executemany):
    """Fence every short maintenance write transaction, not only the ready marker.

    A shared control-row lock prevents a new owner advancing its fence until the
    current fact transaction ends. A lost owner session cannot continue publishing
    through other pooled connections after network work returns.
    """
    owner = _OWNER.get()
    if owner is None or connection.engine.url != owner[0].url:
        return
    if statement.lstrip().split(None, 1)[0].upper() not in {"INSERT", "UPDATE", "DELETE", "WITH"}:
        return
    cursor.execute(
        """SELECT fence FROM ops.data_publication_batch b
WHERE scope_key=%s AND fence=%s AND owner_pid=%s AND state='publishing'
AND EXISTS(SELECT 1 FROM pg_locks l WHERE l.pid=b.owner_pid
 AND l.locktype='advisory' AND l.granted) FOR SHARE""",
        owner[1:],
    )
    if cursor.fetchone() is None:
        raise PublicationNotReady("data_publication_not_ready:owner_lost")


class PublicationNotReady(LookupError):
    pass


def generations(engine):
    with engine.connect() as c:
        return {
            r["scope_key"]: dict(r)
            for r in c.execute(
                text(
                    "SELECT scope_key,channels,securities,state,fence,failure_code "
                    "FROM ops.data_publication_batch ORDER BY scope_key"
                )
            ).mappings()
            if r["scope_key"] != _PUBLISHING.get()
        }


def relevant(row, channels, securities):
    return bool(set(row["channels"]) & set(channels) or set(row["securities"]) & set(securities))


def require_stable(engine, before, channels, securities):
    after = generations(engine)
    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if not any(r and relevant(r, channels, securities) for r in (old, new)):
            continue
        if new is None or new["state"] != "ready" or old != new:
            raise PublicationNotReady("data_publication_not_ready:" + key)
    return after


@contextmanager
def publication(engine, scope_key, channels, securities):
    """Session ownership survives short commits, and releases on process death.

    No timeout marks incomplete data ready. The next owner must run admission and
    preparation again. All maintenance in this context is serialized per scope.
    """
    if not event.contains(Engine, "before_cursor_execute", _fence_write):
        event.listen(Engine, "before_cursor_execute", _fence_write)
    key = "data-publication:" + scope_key
    with engine.connect() as lock:
        acquired = lock.scalar(
            text("SELECT pg_try_advisory_lock(hashtextextended(:key,0))"), dict(key=key)
        )
        lock.commit()
        if not acquired:
            raise PublicationNotReady("data_publication_not_ready:" + scope_key)
        token = None
        owner_token = None
        try:
            fence = lock.scalar(
                text("""
INSERT INTO ops.data_publication_batch(scope_key,channels,securities,state,fence,owner_pid)
VALUES(:scope,CAST(:channels AS jsonb),CAST(:securities AS jsonb),'publishing',1,pg_backend_pid())
ON CONFLICT(scope_key) DO UPDATE SET channels=excluded.channels,
 securities=excluded.securities,state='publishing',fence=ops.data_publication_batch.fence+1,
 owner_pid=pg_backend_pid(),started_at=now(),finished_at=NULL,failure_code=NULL
RETURNING fence
"""),
                dict(
                    scope=scope_key,
                    channels=json.dumps(sorted(channels)),
                    securities=json.dumps(sorted(securities)),
                ),
            )
            lock.commit()
            pid = lock.scalar(text("SELECT pg_backend_pid()"))
            lock.commit()
            token = _PUBLISHING.set(scope_key)
            owner_token = _OWNER.set((engine, scope_key, fence, pid))
            result = {}
            yield result
            if "references" not in result:
                raise PublicationNotReady("data_publication_not_ready:" + scope_key)
            changed = lock.execute(
                text("""UPDATE ops.data_publication_batch SET
 state='ready',finished_at=now(),reference_digest=:digest,failure_code=NULL
 WHERE scope_key=:scope AND fence=:fence AND owner_pid=pg_backend_pid()"""),
                dict(scope=scope_key, fence=fence, digest=sha256_hexdigest(result["references"])),
            ).rowcount
            if changed != 1:
                raise RuntimeError("data_publication_fence_lost")
            lock.commit()
        except BaseException as error:
            if owner_token is not None:
                _OWNER.reset(owner_token)
                owner_token = None
            # A dead owner connection cannot record retry; its durable publishing
            # row already blocks consumers. Preserve the original failure.
            with suppress(SQLAlchemyError):
                lock.rollback()
                if token is not None:
                    lock.execute(
                        text("""UPDATE ops.data_publication_batch SET state='retry',
     finished_at=now(),failure_code=:reason WHERE scope_key=:scope AND fence=:fence
     AND owner_pid=pg_backend_pid()"""),
                        dict(scope=scope_key, fence=fence, reason=str(error)[:500]),
                    )
                    lock.commit()
            raise
        finally:
            if owner_token is not None:
                _OWNER.reset(owner_token)
            if token is not None:
                _PUBLISHING.reset(token)
            with suppress(SQLAlchemyError):
                lock.rollback()
                if not lock.invalidated:
                    lock.execute(
                        text("SELECT pg_advisory_unlock(hashtextextended(:key,0))"), dict(key=key)
                    )
                    lock.commit()
