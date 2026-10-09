import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.runtime.pipeline_worker import PipelineWorker

pytestmark = pytest.mark.integration


def test_task_retry_restart_recovery_and_idempotency(tmp_path):
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    app = SimpleNamespace(state=SimpleNamespace(runtime_engine=engine, runtime_output=tmp_path))
    worker = PipelineWorker(app, cfg["database_url"])
    subject = "test:" + str(uuid.uuid4())
    fp = "test-policy"
    from style_rotation.runtime.task_policy import maintenance_policy

    key = sha256_hexdigest(dict(kind="research", subject=subject, input=fp,
                               maintenance_policy=maintenance_policy("research", subject)))
    called = []

    def operation(_key):
        called.append(True)
        if len(called) == 1:
            raise ValueError("transient_provider_failure")
        with engine.connect() as c:
            current = c.execute(
                text(
                    "SELECT finished_at,failure_code,result FROM ops.pipeline_task WHERE task_key=:key"
                ),
                dict(key=_key),
            ).one()
            assert current.finished_at is None and current.failure_code is None
            assert (
                current.result["previous_attempt"]["failure_code"]
                == "ValueError:transient_provider_failure"
            )
        return {"validated": True}

    try:
        worker.task("research", subject, fp, operation)
        worker.task("research", subject, fp, operation)
        assert len(called) == 1  # persistent retry delay survives caller repetition
        with engine.begin() as c:
            c.execute(
                text(
                    "UPDATE ops.pipeline_task SET state='running',"
                    "heartbeat_at=now()-interval '4 minutes' WHERE task_key=:key"
                ),
                dict(key=key),
            )
        restarted = PipelineWorker(app, cfg["database_url"])
        restarted.task("research", subject, fp, operation)
        restarted.task("research", subject, fp, operation)
        assert len(called) == 2
        with engine.connect() as c:
            row = c.execute(
                text(
                    "SELECT state,attempts,fence,result FROM ops.pipeline_task WHERE task_key=:key"
                ),
                dict(key=key),
            ).one()
        assert row.state == "completed" and row.attempts == 2 and row.fence == 2
        assert row.result["validated"] is True
        metrics = row.result["execution"]
        assert metrics["service_seconds"] >= 0
        assert metrics["workflow_queue_seconds"] >= 0
        assert (
            abs(
                metrics["operation_wall_seconds"]
                - metrics["compute_lane_queue_seconds"]
                - metrics["workflow_queue_seconds"]
                - metrics["service_seconds"]
            )
            < 0.01
        )
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM ops.pipeline_task WHERE subject=:subject"), dict(subject=subject))
        engine.dispose()


def test_completed_task_is_reopened_when_published_state_is_no_longer_valid(tmp_path):
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    worker = PipelineWorker(
        SimpleNamespace(state=SimpleNamespace(runtime_engine=engine, runtime_output=tmp_path)),
        cfg["database_url"],
    )
    subject = "test:" + str(uuid.uuid4())
    fp = "watermark-verification"
    key = sha256_hexdigest(dict(kind="refresh", subject=subject, input=fp))
    state = {"current": False, "calls": 0}

    def operation(_):
        state["calls"] += 1
        state["current"] = True
        return {"through": "verified"}

    def verify():
        if not state["current"]:
            raise ValueError("published_evidence_unreadable")
        return True

    try:
        worker.task("refresh", subject, fp, operation, completed_is_valid=verify)
        worker.task("refresh", subject, fp, operation, completed_is_valid=lambda: state["current"])
        assert state["calls"] == 1
        state["current"] = False
        worker.task("refresh", subject, fp, operation, completed_is_valid=lambda: state["current"])
        assert state["calls"] == 2
        # An operation returning normally cannot mark an invalid publication done.
        state["current"] = False
        worker.task("refresh", subject, fp, lambda _: {}, completed_is_valid=verify)
        with engine.connect() as c:
            row = c.execute(
                text("SELECT state,failure_code FROM ops.pipeline_task WHERE task_key=:key"),
                dict(key=key),
            ).one()
        assert row.state == "retry" and "published_evidence_unreadable" in row.failure_code
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM ops.pipeline_task WHERE subject=:subject"), dict(subject=subject))
        engine.dispose()


@pytest.mark.parametrize(
    "case,should_wake",
    [
        ("ready", True),
        ("pending", False),
        ("other_failure", False),
        ("other_lane", False),
        ("newer_failure", False),
        ("running", False),
    ],
)
def test_ready_publication_only_releases_related_older_missing_history(case, should_wake, tmp_path):
    from contextlib import contextmanager
    from unittest.mock import Mock

    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"], hide_parameters=True)
    assert engine.url.database == "style_rotation_v030_candidate"
    with engine.connect() as c:
        transaction = c.begin()
        try:

            class Sandbox:
                @contextmanager
                def begin(self):
                    with c.begin_nested():
                        yield c

            subject, fp = "test:" + str(uuid.uuid4()), str(uuid.uuid4())
            ready = sha256_hexdigest(
                dict(kind="refresh", subject="ready_market_v1:us_stock_sp500", input=fp)
            )
            c.execute(
                text(
                    "INSERT INTO ops.pipeline_task(task_key,kind,subject,input_fingerprint,state,finished_at) VALUES(:k,'refresh','test-ready',:fp,:state,now())"
                ),
                dict(k=ready, fp=fp, state="pending" if case == "pending" else "completed"),
            )
            c.execute(
                text(
                    "INSERT INTO ops.pipeline_task(task_key,kind,subject,input_fingerprint,state,failure_code,finished_at,next_attempt_at) VALUES(:k,'backtest',:k,:fp,:state,:failure,now()+make_interval(secs=>:offset),now()+interval '1 hour')"
                ),
                dict(
                    k=subject,
                    fp=fp,
                    state="running" if case == "running" else "retry",
                    failure="TimeoutError:network"
                    if case == "other_failure"
                    else "LookupError:asset_history_not_ready",
                    offset=1 if case == "newer_failure" else -1,
                ),
            )
            worker = PipelineWorker(
                SimpleNamespace(
                    state=SimpleNamespace(
                        runtime_engine=Sandbox(),
                        runtime_output=tmp_path,
                        product_management=SimpleNamespace(
                            list=Mock(
                                return_value=[
                                    SimpleNamespace(
                                        product_key=subject,
                                        lifecycle_state="active",
                                        production_activation_channel="production_cn_etf_industry6"
                                        if case == "other_lane"
                                        else "production_us_stock_sp500_current",
                                    )
                                ]
                            )
                        ),
                    )
                ),
                "unused",
            )
            worker.wake_ready_dependents("us_stock_sp500", fp)
            woke = c.scalar(
                text("SELECT next_attempt_at<=now() FROM ops.pipeline_task WHERE task_key=:k"),
                dict(k=subject),
            )
            assert woke is should_wake
        finally:
            transaction.rollback()
    engine.dispose()
