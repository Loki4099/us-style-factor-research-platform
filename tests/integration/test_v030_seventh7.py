"""Exercise production task SQL against an isolated temporary table, never live tasks."""

import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from sqlalchemy import create_engine, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.references import VixAvailabilityPending
from style_rotation.runtime.pipeline_worker import PipelineWorker

pytestmark = pytest.mark.integration


@pytest.fixture
def task_database(tmp_path):
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"], hide_parameters=True)
    assert engine.url.database == "style_rotation_v030_candidate"
    with engine.connect() as connection:
        transaction = connection.begin()
        connection.execute(
            text(
                "CREATE TEMP TABLE seventh_tasks (LIKE ops.pipeline_task INCLUDING ALL) ON COMMIT DROP"
            )
        )

        class IsolatedConnection:
            def execute(self, query, params=None):
                return connection.execute(
                    text(str(query).replace("ops.pipeline_task", "pg_temp.seventh_tasks")),
                    params or {},
                )

        class IsolatedEngine:
            @contextmanager
            def begin(self):
                with connection.begin_nested():
                    yield IsolatedConnection()

        def worker():
            return PipelineWorker(
                NS(state=NS(runtime_engine=IsolatedEngine(), runtime_output=tmp_path)), "unused"
            )

        try:
            yield connection, worker
        finally:
            transaction.rollback()
    engine.dispose()


def insert_old(c, kind="refresh", subject="vix", state="retry"):
    key = sha256_hexdigest(dict(kind=kind, subject=subject, input="same"))
    c.execute(
        text(
            "INSERT INTO pg_temp.seventh_tasks(task_key,kind,subject,input_fingerprint,state,attempts,next_attempt_at) VALUES(:key,:kind,:subject,'same',:state,5,now()+interval '6 hours')"
        ),
        dict(key=key, kind=kind, subject=subject, state=state),
    )
    return key


@pytest.mark.parametrize("kind,subject", [("refresh", "vix"), ("research", "us_stock_sp500")])
def test_upgrade_wakes_once_and_restarts_preserve_completion(task_database, kind, subject):
    c, factory = task_database
    old = insert_old(c, kind=kind, subject=subject)
    calls = []
    factory().task(kind, subject, "same", lambda key: calls.append(key))
    factory().task(kind, subject, "same", lambda key: calls.append(key))
    assert len(calls) == 1 and calls[0] != old
    assert (
        c.scalar(text("SELECT state FROM pg_temp.seventh_tasks WHERE task_key=:key"), dict(key=old))
        == "superseded"
    )
    assert c.scalar(text("SELECT count(*) FROM pg_temp.seventh_tasks")) == 2


def test_partial_publication_waits_across_restart_and_can_finish_when_due(task_database):
    c, factory = task_database
    insert_old(c)
    retry = datetime.now(UTC) + timedelta(minutes=30)
    calls = []

    def partial(key):
        calls.append(key)
        raise VixAvailabilityPending(retry, {"coverage_end": "2026-10-02", "source_current": False})

    factory().task("refresh", "vix", "same", partial)
    factory().task("refresh", "vix", "same", partial)
    assert len(calls) == 1
    row = (
        c.execute(
            text("SELECT * FROM pg_temp.seventh_tasks WHERE task_key=:key"), dict(key=calls[0])
        )
        .mappings()
        .one()
    )
    assert row["state"] == "retry" and row["attempts"] == 1
    assert row["next_attempt_at"] > datetime.now(UTC) + timedelta(minutes=29)
    assert row["result"]["publication"]["coverage_end"] == "2026-10-02"
    c.execute(
        text(
            "UPDATE pg_temp.seventh_tasks SET next_attempt_at=now()-interval '1 second' WHERE task_key=:key"
        ),
        dict(key=calls[0]),
    )
    factory().task("refresh", "vix", "same", lambda key: {"source_current": True})
    assert (
        c.scalar(
            text("SELECT state FROM pg_temp.seventh_tasks WHERE task_key=:key"), dict(key=calls[0])
        )
        == "completed"
    )


def test_unrelated_maintenance_keeps_old_backoff(task_database):
    c, factory = task_database
    insert_old(c, subject="cn_etf_industry6")
    calls = []
    factory().task("refresh", "cn_etf_industry6", "same", lambda key: calls.append(key))
    assert not calls
    assert c.scalar(text("SELECT state FROM pg_temp.seventh_tasks")) == "retry"


def test_source_errors_keep_backoff_under_new_policy(task_database):
    c, factory = task_database
    calls = []

    def broken(key):
        calls.append(key)
        raise OSError("source_unreachable")

    factory().task("refresh", "vix", "same", broken)
    factory().task("refresh", "vix", "same", broken)
    assert len(calls) == 1
    row = c.execute(text("SELECT * FROM pg_temp.seventh_tasks")).mappings().one()
    assert row["state"] == "retry" and row["failure_code"] == "OSError:source_unreachable"
    assert not row["result"].get("waiting_for_availability", False)
